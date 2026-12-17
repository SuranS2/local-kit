"""2-Zone privacy-routed Decision Engine (`lk decide`): local Basalt vs direct Google Decisions API."""

from __future__ import annotations

import base64
import json
import mimetypes
import pathlib
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from local_kit.config import LocalKitConfig, redact_text
from local_kit.llm import HttpPostFn, chat_local
from local_kit.secrets import load_gemini_key, scrub_secret

VALID_DECISION_ZONES = ("local", "public")
VALID_RESOLUTIONS = ("low", "medium", "high")

_GOOGLE_API_HOSTS = {"generativelanguage.googleapis.com"}

_PERMANENT_SECRET_EXTS = {
    ".env",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    ".kdbx",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".dpapi",
}
_PERMANENT_SECRET_NAMES = {
    ".env",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".htpasswd",
    "credentials.json",
    "secrets.json",
    "gemini.meta.json",
    "id_rsa",
    "id_ed25519",
}
_ENV_TEMPLATE_NAMES = {".env.example", ".env.sample", ".env.template"}
_PROTECTED_DIR_RE = re.compile(r"(?:^|/)\.(?:ssh|aws|gnupg|codex|antigravity|gemini)(?:/|$)", re.IGNORECASE)

DECISION_PRESETS: Dict[str, Dict[str, Dict[str, Any]]] = {
    "job-screen": {
        "is_eligible": {
            "type": "noul",
            "instructions": "Does the job posting appear eligible for a candidate without disqualifying mandatory experience, visa, or degree blockers (considering provided context if any)?",
        },
        "location_ok": {
            "type": "noul",
            "instructions": "Are the work location, hybrid/remote arrangement, and schedule reasonable or compatible with standard expectations?",
        },
        "portfolio_required": {
            "type": "noul",
            "instructions": "Does this posting explicitly require submitting a portfolio, GitHub link, or take-home assignment?",
        },
        "stack_match": {
            "type": "score",
            "instructions": "Rate technical stack alignment against the provided context or modern backend/AI agent engineering skills.",
            "criteria": [
                "Unrelated",
                "Low overlap",
                "Partial overlap",
                "Strong match",
                "Exact core stack match",
            ],
        },
        "role_track": {
            "type": "choice",
            "instructions": "Classify the primary engineering track of this job posting.",
            "criteria": {
                "backend": "Server, API, database, distributed systems, or cloud infrastructure engineering",
                "ai_agent": "LLM, AI agent orchestration, RAG, ML systems, or AI application engineering",
                "fullstack": "Combined frontend and backend product engineering",
                "frontend": "Web UI, React/Next/Vue, or client-side browser engineering",
                "other": "Mobile, embedded, QA, DevOps-only, non-engineering, or unclear",
            },
        },
    },
    "form-gate": {
        "has_validation_error": {
            "type": "noul",
            "instructions": "Does the page or screenshot show a required-field warning, red error banner, or form validation failure?",
        },
        "is_session_expired": {
            "type": "noul",
            "instructions": "Does the page or screenshot indicate a login prompt, expired session modal, or authentication redirect?",
        },
        "has_captcha": {
            "type": "noul",
            "instructions": "Does the page or screenshot show a CAPTCHA, Cloudflare Turnstile, or human verification challenge?",
        },
        "is_submitted": {
            "type": "noul",
            "instructions": "Does the page or screenshot confirm that the form or application was already successfully submitted?",
        },
        "next_action": {
            "type": "choice",
            "instructions": "Choose the single safest next action for an automated browser worker.",
            "criteria": {
                "continue": "No errors, no blockers, and not yet submitted; safe to proceed filling or advancing",
                "fix_errors": "Validation errors or missing required fields are visible and can be corrected",
                "handoff_user": "Login required, CAPTCHA/anti-bot gate, payment, or final submission approval needed",
                "done": "Submission confirmation is clearly visible",
            },
        },
    },
    "essay-rubric": {
        "answers_prompt": {
            "type": "score",
            "instructions": "Rate how directly and completely the draft answers the essay question/prompt.",
            "criteria": [
                "Off-topic",
                "Weakly addresses",
                "Partially addresses",
                "Clearly addresses",
                "Directly and thoroughly answers",
            ],
        },
        "quantified_evidence": {
            "type": "score",
            "instructions": "Rate the presence of concrete project facts, technical metrics, or measurable outcomes.",
            "criteria": [
                "No concrete evidence",
                "Vague claims",
                "Some examples",
                "Clear metrics/results",
                "Strong quantified impact with context",
            ],
        },
        "role_keyword_alignment": {
            "type": "score",
            "instructions": "Rate alignment with relevant engineering skills and job requirements.",
            "criteria": [
                "None",
                "Minimal",
                "Moderate",
                "Strong",
                "Highly tailored",
            ],
        },
        "excessive_cliches": {
            "type": "noul",
            "instructions": "Does the draft rely heavily on generic buzzwords, vague platitudes, or unsupported exaggeration?",
        },
        "structure_clarity": {
            "type": "score",
            "instructions": "Rate paragraph structure, logical flow, and readability.",
            "criteria": [
                "Disorganized",
                "Hard to follow",
                "Readable",
                "Well-structured",
                "Crisp and compelling",
            ],
        },
    },
}

PublicHttpPostFn = Callable[[str, Dict[str, Any], Dict[str, str], int], Dict[str, Any]]
KeyLoaderFn = Callable[[], Tuple[str, Dict[str, Any]]]


def is_permanent_secret_path(path_str: str) -> Tuple[bool, List[str]]:
    """Fail-closed check for credential/secret paths that must never cross to public APIs."""
    if not path_str:
        return False, []
    norm = str(path_str).replace("\\", "/")
    p = pathlib.Path(path_str)
    name_low = p.name.lower()
    reasons: List[str] = []

    if name_low not in _ENV_TEMPLATE_NAMES:
        if name_low in _PERMANENT_SECRET_NAMES or name_low.startswith(".env."):
            reasons.append(f"secret_name:{name_low}")
        if p.suffix.lower() in _PERMANENT_SECRET_EXTS:
            reasons.append(f"secret_extension:{p.suffix.lower()}")
    if _PROTECTED_DIR_RE.search(norm):
        reasons.append("protected_directory")
    return bool(reasons), reasons


def _read_input_file_text(file_path: str) -> str:
    p = pathlib.Path(file_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Input file not found: {p}")
    suf = p.suffix.lower()
    if suf == ".pdf":
        import fitz

        doc = fitz.open(str(p))
        txt = "\n".join(page.get_text("text").strip() for page in doc[:8])
        doc.close()
        return txt
    if suf == ".docx":
        import docx

        doc = docx.Document(str(p))
        return "\n".join(para.text for para in doc.paragraphs)
    return p.read_text(encoding="utf-8", errors="replace")


def _load_questions(preset: Optional[str], questions: Optional[Any]) -> Tuple[Dict[str, Dict[str, Any]], Optional[str]]:
    if questions is None:
        key = (preset or "job-screen").strip()
        if key not in DECISION_PRESETS:
            raise ValueError(f"Unknown preset {key!r}; valid presets: {sorted(DECISION_PRESETS.keys())}")
        return dict(DECISION_PRESETS[key]), key

    if isinstance(questions, str):
        raw_str = questions.strip()
        q_path = pathlib.Path(raw_str)
        obj = json.loads(q_path.read_text(encoding="utf-8")) if q_path.is_file() else json.loads(raw_str)
    elif isinstance(questions, dict):
        obj = questions
    else:
        raise ValueError("questions must be a dict, JSON string, or path to a JSON file.")

    return validate_questions(obj), preset


def validate_questions(questions: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    if not isinstance(questions, dict) or not questions:
        raise ValueError("questions must be a non-empty mapping.")
    if len(questions) > 1000:
        raise ValueError("Decisions API supports at most 1000 questions per request.")

    cleaned: Dict[str, Dict[str, Any]] = {}
    for qid, spec in questions.items():
        if not isinstance(qid, str) or not qid.strip():
            raise ValueError("Question IDs must be non-empty strings.")
        if not isinstance(spec, dict):
            raise ValueError(f"Question {qid!r} must be a mapping.")
        qtype = str(spec.get("type") or "").strip().lower()
        instr = str(spec.get("instructions") or "").strip()
        if qtype not in ("noul", "choice", "score"):
            raise ValueError(f"Question {qid!r} has unsupported type {qtype!r}; expected noul|choice|score.")
        if not instr:
            raise ValueError(f"Question {qid!r} requires non-empty instructions.")
        entry: Dict[str, Any] = {"type": qtype, "instructions": instr}
        if qtype == "choice":
            crit = spec.get("criteria")
            if not isinstance(crit, dict) or not (2 <= len(crit) <= 255):
                raise ValueError(f"Question {qid!r} (choice) requires criteria dict with 2..255 options.")
            entry["criteria"] = {str(k): str(v) for k, v in crit.items()}
        elif qtype == "score":
            crit = spec.get("criteria")
            if not isinstance(crit, list) or not (2 <= len(crit) <= 255):
                raise ValueError(f"Question {qid!r} (score) requires criteria list with 2..255 ordered levels.")
            entry["criteria"] = [str(item) for item in crit]
        cleaned[qid.strip()] = entry
    return cleaned


def _apply_redact_terms(text: str, terms: Sequence[str]) -> Tuple[str, bool]:
    out = text
    applied = False
    for raw in terms:
        term = str(raw or "").strip()
        if term and term in out:
            out = out.replace(term, "[REDACTED:TERM]")
            applied = True
    return out, applied


def _utc_today_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _consume_daily_quota(usage_path: pathlib.Path, daily_limit: int) -> Dict[str, Any]:
    today = _utc_today_str()
    data: Dict[str, Any] = {"date": today, "count": 0}
    if usage_path.is_file():
        try:
            loaded = json.loads(usage_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("date") == today:
                data["count"] = max(0, int(loaded.get("count", 0)))
        except Exception:
            pass

    if data["count"] >= daily_limit:
        raise RuntimeError(f"Daily public decision limit reached ({data['count']}/{daily_limit} for {today}).")

    data["count"] += 1
    usage_path.parent.mkdir(parents=True, exist_ok=True)
    usage_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"date": today, "used": data["count"], "limit": daily_limit}


def _default_public_http_post(
    url: str,
    payload: Dict[str, Any],
    headers: Dict[str, str],
    timeout_sec: int = 30,
) -> Dict[str, Any]:
    parsed = urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in _GOOGLE_API_HOSTS:
        raise ValueError(f"Public decision URL must target Google Generative Language HTTPS API, got {url!r}")
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            pass
        raise RuntimeError(f"Google Decisions HTTP {exc.code}: {body or exc.reason}") from None


def _encode_public_image_part(
    image_path: str,
    *,
    max_bytes: int,
    resolution: str,
) -> Dict[str, Any]:
    p = pathlib.Path(image_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Image not found: {p}")
    raw = p.read_bytes()
    if len(raw) > max_bytes:
        raise ValueError(f"Image exceeds max_image_bytes ({len(raw)} > {max_bytes}).")
    mime, _ = mimetypes.guess_type(str(p))
    if not mime or not mime.startswith("image/"):
        mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
    return {
        "type": "image",
        "data": base64.b64encode(raw).decode("ascii"),
        "mime_type": mime,
        "resolution": resolution,
    }


def _normalize_public_answers(
    raw_answers: Dict[str, Any],
    questions: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    normalized: Dict[str, Any] = {}
    for qid, spec in questions.items():
        ans = raw_answers.get(qid)
        if not isinstance(ans, dict):
            continue
        qtype = spec["type"]
        conf = ans.get("confidence")
        if qtype == "noul":
            prob = float(ans.get("noul", 0.0))
            normalized[qid] = {
                "type": "noul",
                "value": prob >= 0.5,
                "probability": round(prob, 4),
                "confidence": round(float(conf), 4) if conf is not None else None,
            }
        elif qtype == "choice":
            probs = ans.get("probabilities") if isinstance(ans.get("probabilities"), dict) else {}
            normalized[qid] = {
                "type": "choice",
                "value": ans.get("choice"),
                "probabilities": probs,
                "confidence": round(float(conf), 4) if conf is not None else None,
            }
        elif qtype == "score":
            legend = ans.get("legend") if isinstance(ans.get("legend"), list) else list(spec["criteria"])
            probs = ans.get("probabilities") if isinstance(ans.get("probabilities"), dict) else {}
            score_val = float(ans.get("score", 0.0))
            best_level = None
            if probs:
                best_level = max(probs.items(), key=lambda kv: float(kv[1]))[0]
            elif legend:
                idx = min(len(legend) - 1, max(0, int(round(score_val * (len(legend) - 1)))))
                best_level = legend[idx]
            normalized[qid] = {
                "type": "score",
                "expected_score": round(score_val, 4),
                "best_level": best_level,
                "probabilities": probs,
                "legend": legend,
                "confidence": round(float(conf), 4) if conf is not None else None,
            }
    return normalized


def build_local_decision_schema(questions: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Build strict JSON schema so local Basalt outputs calibrated structured fields."""
    props: Dict[str, Any] = {}
    required: List[str] = []
    for qid, spec in questions.items():
        qtype = spec["type"]
        required.append(qid)
        if qtype == "noul":
            props[qid] = {
                "type": "object",
                "properties": {
                    "probability": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                    "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                },
                "required": ["probability", "confidence"],
                "additionalProperties": False,
            }
        elif qtype == "choice":
            props[qid] = {
                "type": "object",
                "properties": {
                    "choice": {"type": "string", "enum": list(spec["criteria"].keys())},
                    "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                },
                "required": ["choice", "confidence"],
                "additionalProperties": False,
            }
        elif qtype == "score":
            props[qid] = {
                "type": "object",
                "properties": {
                    "level_index": {"type": "integer", "minimum": 0, "maximum": len(spec["criteria"]) - 1},
                    "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                },
                "required": ["level_index", "confidence"],
                "additionalProperties": False,
            }
    return {
        "type": "object",
        "properties": props,
        "required": required,
        "additionalProperties": False,
    }


def _parse_json_object(raw: str) -> Dict[str, Any]:
    txt = str(raw or "").strip()
    if txt.startswith("```"):
        lines = txt.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        txt = "\n".join(lines).strip()
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end > start:
        parsed = json.loads(txt[start : end + 1])
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("Local model output is not a valid JSON object.")


def _normalize_local_answers(
    raw_answers: Dict[str, Any],
    questions: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    normalized: Dict[str, Any] = {}
    for qid, spec in questions.items():
        ans = raw_answers.get(qid)
        if not isinstance(ans, dict):
            continue
        qtype = spec["type"]
        conf = ans.get("confidence", 0.5)
        conf_val = min(1.0, max(0.0, float(conf)))
        if qtype == "noul":
            prob = min(1.0, max(0.0, float(ans.get("probability", 0.0))))
            normalized[qid] = {
                "type": "noul",
                "value": prob >= 0.5,
                "probability": round(prob, 4),
                "confidence": round(conf_val, 4),
            }
        elif qtype == "choice":
            choice_val = str(ans.get("choice") or "")
            if choice_val not in spec["criteria"]:
                choice_val = next(iter(spec["criteria"].keys()))
            normalized[qid] = {
                "type": "choice",
                "value": choice_val,
                "probabilities": {choice_val: round(conf_val, 4)},
                "confidence": round(conf_val, 4),
            }
        elif qtype == "score":
            legend = list(spec["criteria"])
            idx = int(ans.get("level_index", 0))
            idx = min(len(legend) - 1, max(0, idx))
            denom = max(1, len(legend) - 1)
            expected = idx / float(denom)
            normalized[qid] = {
                "type": "score",
                "expected_score": round(expected, 4),
                "best_level": legend[idx],
                "level_index": idx,
                "legend": legend,
                "confidence": round(conf_val, 4),
            }
    return normalized


def _error(code: str, message: str, *, zone: str, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": False, "zone": zone, "error_code": code, "error": message}
    out.update(extra)
    return out


def run_decision(
    *,
    zone: str = "local",
    preset: Optional[str] = None,
    questions: Optional[Any] = None,
    text: Optional[str] = None,
    file_path: Optional[str] = None,
    image_paths: Optional[Sequence[str]] = None,
    context: Optional[str] = None,
    redact_for_public: bool = False,
    redact_terms: Optional[Sequence[str]] = None,
    resolution: str = "medium",
    config: Optional[LocalKitConfig] = None,
    track_override: Optional[str] = None,
    store_dir: Optional[pathlib.Path] = None,
    key_loader: Optional[KeyLoaderFn] = None,
    public_http_post_fn: Optional[PublicHttpPostFn] = None,
    local_http_post_fn: Optional[HttpPostFn] = None,
) -> Dict[str, Any]:
    """Evaluate structured questions against text/file/image in 'local' or 'public' zone."""
    clean_zone = str(zone or "local").strip().lower()
    if clean_zone not in VALID_DECISION_ZONES:
        return _error("ERR_INVALID_ZONE", f"Zone must be 'local' or 'public', got {zone!r}.", zone=clean_zone)

    clean_res = str(resolution or "medium").strip().lower()
    if clean_res not in VALID_RESOLUTIONS:
        return _error("ERR_INVALID_RESOLUTION", f"Resolution must be one of {VALID_RESOLUTIONS}.", zone=clean_zone)

    cfg = config or LocalKitConfig.load()
    imgs = [str(p) for p in (image_paths or []) if str(p).strip()]
    terms = [str(t) for t in (redact_terms or []) if str(t).strip()]

    try:
        q_map, resolved_preset = _load_questions(preset, questions)
    except Exception as exc:
        return _error("ERR_INVALID_QUESTIONS", str(exc), zone=clean_zone)

    parts: List[str] = []
    if context and context.strip():
        parts.append(f"[Evaluation Context]\n{context.strip()}")
    if text and text.strip():
        parts.append(text.strip())
    if file_path:
        try:
            parts.append(_read_input_file_text(file_path).strip())
        except Exception as exc:
            return _error("ERR_INPUT_READ_FAILED", str(exc), zone=clean_zone)

    combined_text = "\n\n".join(p for p in parts if p)
    if not combined_text and not imgs:
        return _error("ERR_EMPTY_INPUT", "Provide --text, --file, --image, or stdin input.", zone=clean_zone)

    if len(combined_text) > cfg.decision.max_input_chars:
        return _error(
            "ERR_INPUT_TOO_LARGE",
            f"Input text exceeds max_input_chars ({len(combined_text)} > {cfg.decision.max_input_chars}).",
            zone=clean_zone,
        )
    if len(imgs) > cfg.decision.max_images:
        return _error(
            "ERR_TOO_MANY_IMAGES",
            f"Too many images ({len(imgs)} > {cfg.decision.max_images}).",
            zone=clean_zone,
        )

    if clean_zone == "local":
        return _execute_local(
            cfg=cfg,
            q_map=q_map,
            resolved_preset=resolved_preset,
            combined_text=combined_text,
            imgs=imgs,
            track_override=track_override,
            local_http_post_fn=local_http_post_fn,
        )

    return _execute_public(
        cfg=cfg,
        q_map=q_map,
        resolved_preset=resolved_preset,
        combined_text=combined_text,
        file_path=file_path,
        imgs=imgs,
        redact_for_public=bool(redact_for_public),
        redact_terms=terms,
        resolution=clean_res,
        store_dir=store_dir,
        key_loader=key_loader,
        public_http_post_fn=public_http_post_fn,
    )


def _execute_local(
    *,
    cfg: LocalKitConfig,
    q_map: Dict[str, Dict[str, Any]],
    resolved_preset: Optional[str],
    combined_text: str,
    imgs: List[str],
    track_override: Optional[str],
    local_http_post_fn: Optional[HttpPostFn],
) -> Dict[str, Any]:
    schema = build_local_decision_schema(q_map)
    prompt = (
        "Evaluate the input strictly against the questions spec below and return JSON matching the schema.\n"
        f"Questions:\n{json.dumps(q_map, ensure_ascii=False)}\n\n"
        f"Input:\n{combined_text or '[See attached image]'}"
    )
    sys_msg = (
        "You are a deterministic scoring and classification engine. "
        "Output ONLY a valid JSON object adhering strictly to the response schema. "
        "Never echo input prose or personal identifiers."
    )
    t0 = time.perf_counter()
    res = chat_local(
        prompt,
        config=cfg,
        track_override=track_override or "basalt-2.65",
        system_prompt=sys_msg,
        image_paths=imgs or None,
        think=False,
        temperature=0.0,
        response_format={
            "type": "json_schema",
            "json_schema": {"name": "decision_eval", "strict": True, "schema": schema},
        },
        http_post_fn=local_http_post_fn,
    )
    latency_ms = int((time.perf_counter() - t0) * 1000)
    if not res.get("ok"):
        return _error(
            res.get("error_code") or "ERR_LOCAL_DECISION_FAILED",
            res.get("error") or "Local decision inference failed.",
            zone="local",
            provider="basalt",
            model=res.get("model"),
            latency_ms=latency_ms,
        )
    try:
        parsed = _parse_json_object(res.get("response", ""))
        answers = _normalize_local_answers(parsed, q_map)
    except Exception as exc:
        return _error(
            "ERR_LOCAL_PARSE_FAILED",
            f"Failed to parse structured decision JSON from local model: {exc}",
            zone="local",
            provider="basalt",
            model=res.get("model"),
            latency_ms=latency_ms,
        )
    return {
        "ok": True,
        "zone": "local",
        "provider": "basalt",
        "model": res.get("model"),
        "preset": resolved_preset,
        "tier": "local",
        "redacted_flags": [],
        "latency_ms": latency_ms,
        "answers": answers,
    }


def _execute_public(
    *,
    cfg: LocalKitConfig,
    q_map: Dict[str, Dict[str, Any]],
    resolved_preset: Optional[str],
    combined_text: str,
    file_path: Optional[str],
    imgs: List[str],
    redact_for_public: bool,
    redact_terms: List[str],
    resolution: str,
    store_dir: Optional[pathlib.Path],
    key_loader: Optional[KeyLoaderFn],
    public_http_post_fn: Optional[PublicHttpPostFn],
) -> Dict[str, Any]:
    for candidate_path in ([file_path] if file_path else []) + imgs:
        is_perm, perm_reasons = is_permanent_secret_path(candidate_path)
        if is_perm:
            return _error(
                "ERR_SECRET_FILE_BLOCKED",
                "Credential or secret files are permanently blocked from --zone public.",
                zone="public",
                reasons=perm_reasons,
            )

    loader = key_loader or (lambda: load_gemini_key(store_dir=store_dir))
    try:
        api_key, key_meta = loader()
    except Exception as exc:
        return _error("ERR_KEY_NOT_CONFIGURED", str(exc), zone="public")

    tier = str(key_meta.get("tier") or "free").lower()
    if tier != "paid" and (redact_for_public or resolved_preset == "essay-rubric"):
        return _error(
            "ERR_FREE_TIER_BLOCKS_ESSAY_PUBLIC",
            "Free-tier key blocks essay-rubric / --redact-for-public on --zone public. Use --zone local (Basalt) or configure a paid key.",
            zone="public",
            tier=tier,
        )

    redacted_text, matched_flags = redact_text(combined_text)
    path_sens, path_reasons = cfg.is_sensitive_path(file_path) if file_path else (False, [])
    has_sensitive = bool(matched_flags) or path_sens

    applied_flags = list(matched_flags)
    if has_sensitive and not redact_for_public:
        return _error(
            "ERR_PII_BLOCKED_FOR_PUBLIC",
            "Sensitive path or PII/secret pattern detected; blocked from --zone public without --redact-for-public.",
            zone="public",
            tier=tier,
            matched_flags=matched_flags + path_reasons,
        )

    outbound_text = redacted_text if redact_for_public else combined_text
    if redact_for_public and redact_terms:
        outbound_text, term_applied = _apply_redact_terms(outbound_text, redact_terms)
        if term_applied:
            applied_flags.append("CUSTOM_TERM")
    if path_sens and redact_for_public:
        applied_flags.extend(path_reasons)

    try:
        daily_usage = _consume_daily_quota(cfg.decision.usage_path, cfg.decision.daily_limit)
    except Exception as exc:
        return _error("ERR_DAILY_LIMIT_EXCEEDED", str(exc), zone="public", tier=tier)

    if imgs:
        input_payload: Any = []
        if outbound_text:
            input_payload.append({"type": "text", "text": outbound_text})
        for img_path in imgs:
            try:
                input_payload.append(
                    _encode_public_image_part(
                        img_path,
                        max_bytes=cfg.decision.max_image_bytes,
                        resolution=resolution,
                    )
                )
            except Exception as exc:
                return _error("ERR_IMAGE_LOAD_FAILED", scrub_secret(str(exc), api_key), zone="public", tier=tier)
    else:
        input_payload = outbound_text

    payload = {
        "model": cfg.decision.model,
        "input": input_payload,
        "questions": q_map,
    }
    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
    }
    poster = public_http_post_fn or _default_public_http_post
    t0 = time.perf_counter()
    try:
        resp = poster(cfg.decision.endpoint, payload, headers, cfg.decision.timeout_sec)
    except Exception as exc:
        return _error(
            "ERR_GOOGLE_DECISIONS_FAILED",
            scrub_secret(str(exc), api_key),
            zone="public",
            provider="google",
            model=cfg.decision.model,
            tier=tier,
            daily_usage=daily_usage,
        )
    latency_ms = int((time.perf_counter() - t0) * 1000)

    raw_answers = resp.get("answers") if isinstance(resp, dict) else None
    if not isinstance(raw_answers, dict):
        return _error(
            "ERR_GOOGLE_DECISIONS_INVALID_RESPONSE",
            "Decisions API response missing 'answers' object.",
            zone="public",
            provider="google",
            model=cfg.decision.model,
            tier=tier,
            daily_usage=daily_usage,
            latency_ms=latency_ms,
        )

    return {
        "ok": True,
        "zone": "public",
        "provider": "google",
        "model": cfg.decision.model,
        "preset": resolved_preset,
        "tier": tier,
        "redacted_flags": applied_flags,
        "daily_usage": daily_usage,
        "usage": resp.get("usage"),
        "latency_ms": latency_ms,
        "answers": _normalize_public_answers(raw_answers, q_map),
    }
