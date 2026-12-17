"""CPU-only web context engine with zone/session isolation and FTS5 off-context recall (0 MiB VRAM)."""

from __future__ import annotations

import contextlib
import datetime
import json
import pathlib
import re
import sqlite3
from typing import Any, Dict, Iterator, List, Optional, Tuple

from local_kit.config import LocalKitConfig, redact_text
from local_kit.cpu_rag import _sanitize_fts_query

VALID_ZONES = ("cloud", "local")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

INTERACTIVE_ROLES = {
    "button", "link", "textbox", "searchbox", "combobox", "checkbox", "radio",
    "switch", "tab", "menuitem", "option", "slider", "spinbutton",
}

_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style|svg)\b[^>]*>[\s\S]*?</\1\s*>", re.IGNORECASE
)
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_ISO_TS_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)
_CLOCK_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_HEX_ID_RE = re.compile(r"\b(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{8,}\b")
_REF_ATTR_RE = re.compile(r"\s*\[(?:ref|id)=[^\]]*\]")
_ARIA_LINE_RE = re.compile(
    r'^(?P<indent>\s*)(?:-\s*)?(?P<role>[A-Za-z][A-Za-z0-9_-]*)'
    r'(?:\s+"(?P<name>(?:[^"\\]|\\.)*)")?'
    r'(?:\s+\[[^\]]*\])?'
    r'(?:\s*:\s*(?P<value>.*))?$'
)


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _truncate_utf8(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    raw = (text or "").encode("utf-8")
    if len(raw) <= max_bytes:
        return text or ""
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _est_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _validate_zone(zone: str) -> str:
    if zone not in VALID_ZONES:
        raise ValueError(f"Invalid zone {zone!r}; allowed: {VALID_ZONES}")
    return zone


def _validate_session_id(session_id: str) -> str:
    if not isinstance(session_id, str) or not SESSION_ID_RE.match(session_id):
        raise ValueError(f"Invalid session_id {session_id!r}")
    return session_id


def _strip_noise(text: str) -> str:
    cleaned = _SCRIPT_STYLE_RE.sub("", text or "")
    cleaned = _UUID_RE.sub("[id]", cleaned)
    cleaned = _ISO_TS_RE.sub("", cleaned)
    cleaned = _CLOCK_RE.sub("", cleaned)
    cleaned = _HEX_ID_RE.sub("[id]", cleaned)
    cleaned = _REF_ATTR_RE.sub("", cleaned)
    return cleaned


def canonicalize_aria(
    raw_text: str, max_bytes: int = 2048
) -> Tuple[str, List[Dict[str, str]], int]:
    """Strip volatile noise and parse ARIA snapshot into normalized node dicts."""
    cleaned = _strip_noise(raw_text or "")
    nodes: List[Dict[str, str]] = []
    out_lines: List[str] = []
    stack: List[Tuple[int, str]] = []

    for raw_line in cleaned.splitlines():
        if not raw_line.strip():
            continue
        line = raw_line.rstrip()
        indent = len(line) - len(line.lstrip(" \t"))
        stripped = line.strip()
        if stripped.startswith("- "):
            stripped = stripped[2:].strip()
        match = _ARIA_LINE_RE.match(stripped)
        if match:
            role = match.group("role").strip()
            name = (match.group("name") or "").replace('\\"', '"')
            value = (match.group("value") or "").strip()
        else:
            role = "text"
            name = stripped
            value = ""

        while stack and indent <= stack[-1][0]:
            stack.pop()
        container = stack[-1][1] if stack else ""
        label = f"{role} {name}".strip()
        node = {
            "role": role,
            "name": name,
            "container": container,
            "value": value,
            "line": stripped,
        }
        nodes.append(node)
        out_lines.append(f"{container + ' > ' if container else ''}{stripped}" if container else stripped)
        stack.append((indent, label))

    pruned = _truncate_utf8("\n".join(out_lines), max_bytes)
    interactive_count = sum(1 for n in nodes if n["role"].lower() in INTERACTIVE_ROLES)
    return pruned, nodes, interactive_count


def _slot_nodes(nodes: List[Dict[str, str]]) -> List[Tuple[Tuple[str, str, str], int, Dict[str, str]]]:
    counts: Dict[Tuple[str, str, str], int] = {}
    out: List[Tuple[Tuple[str, str, str], int, Dict[str, str]]] = []
    for node in nodes or []:
        key = (
            str(node.get("role", "")),
            str(node.get("name", "")),
            str(node.get("container", "")),
        )
        idx = counts.get(key, 0)
        counts[key] = idx + 1
        out.append((key, idx, node))
    return out


def _fmt_node(tag: str, node: Dict[str, str], extra: str = "") -> str:
    role = node.get("role", "")
    name = node.get("name", "")
    container = node.get("container", "")
    value = node.get("value", "")
    parts = [f"{tag}: {role} \"{name}\""]
    if container:
        parts.append(f"[in {container}]")
    if value:
        parts.append(f"= {value}")
    if extra:
        parts.append(extra)
    return " ".join(parts)


def semantic_aria_diff(
    prev_nodes: List[Dict[str, str]],
    next_nodes: List[Dict[str, str]],
    max_bytes: int = 1536,
) -> str:
    """Emit deterministic +ADDED / ~CHANGED / -REMOVED lines keyed on (role, name, container)."""
    prev_slots = _slot_nodes(prev_nodes)
    next_slots = _slot_nodes(next_nodes)
    prev_map = {(k, i): n for k, i, n in prev_slots}
    next_map = {(k, i): n for k, i, n in next_slots}

    added: List[str] = []
    changed: List[str] = []
    removed: List[str] = []
    for key, idx, node in next_slots:
        ident = (key, idx)
        if ident not in prev_map:
            added.append(_fmt_node("+ ADDED", node))
        else:
            old = prev_map[ident]
            if old.get("value", "") != node.get("value", "") or old.get("line", "") != node.get("line", ""):
                changed.append(
                    _fmt_node("~ CHANGED", node, f"(was {old.get('value', '')!r})")
                )
    for key, idx, node in prev_slots:
        if (key, idx) not in next_map:
            removed.append(_fmt_node("- REMOVED", node))

    lines = added + changed + removed
    if not lines:
        return "(no accessibility changes)"
    return _truncate_utf8("\n".join(lines), max_bytes)


class WebContextStore:
    """Zone-isolated SQLite Store: off-context ARIA snapshots + epoch ledger + checkpoints."""

    def __init__(
        self,
        zone: str = "cloud",
        config: Optional[LocalKitConfig] = None,
        *,
        db_dir: Optional[pathlib.Path] = None,
    ) -> None:
        self.zone = _validate_zone(zone)
        self.config = config or LocalKitConfig.load()
        base_dir = pathlib.Path(db_dir) if db_dir else self.config.cpu_rag.db_path.parent
        self.db_dir = base_dir
        self.db_path = base_dir / f"web_ctx_{self.zone}.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    epoch INTEGER NOT NULL DEFAULT 1,
                    turn_count INTEGER NOT NULL DEFAULT 0,
                    est_tokens INTEGER NOT NULL DEFAULT 0,
                    url TEXT,
                    last_nodes_json TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    url TEXT NOT NULL,
                    content TEXT NOT NULL,
                    pruned_aria TEXT NOT NULL,
                    interactive_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_snapshots_session ON snapshots(session_id);
                CREATE VIRTUAL TABLE IF NOT EXISTS snapshots_fts USING fts5(
                    content,
                    url,
                    content='snapshots',
                    content_rowid='id'
                );
                CREATE TABLE IF NOT EXISTS epoch_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    epoch INTEGER NOT NULL,
                    turn INTEGER NOT NULL,
                    url TEXT,
                    summary TEXT NOT NULL,
                    receipt_json TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ledger_session ON epoch_ledger(session_id, epoch);
                """
            )

    def _safe_text(self, text: str) -> str:
        if self.zone != "cloud" or not text:
            return text or ""
        return redact_text(text)[0]

    def _safe_obj(self, obj: Any) -> Any:
        if self.zone != "cloud":
            return obj
        if isinstance(obj, str):
            return redact_text(obj)[0]
        if isinstance(obj, list):
            return [self._safe_obj(x) for x in obj]
        if isinstance(obj, tuple):
            return [self._safe_obj(x) for x in obj]
        if isinstance(obj, dict):
            return {k: self._safe_obj(v) for k, v in obj.items()}
        return obj

    def _safe_nodes(self, nodes: List[Dict[str, str]]) -> List[Dict[str, str]]:
        if self.zone != "cloud":
            return nodes
        safe: List[Dict[str, str]] = []
        for n in nodes:
            safe.append({k: self._safe_text(str(v)) for k, v in n.items()})
        return safe

    def _build_checkpoint(
        self,
        session_id: str,
        epoch: int,
        url: str,
        receipt: Any,
        pruned_aria: str,
        ledger_rows: List[sqlite3.Row],
    ) -> str:
        lines = [f"CHECKPOINT session={session_id} epoch={epoch}", f"URL: {url or ''}"]
        if receipt is not None:
            rtxt = json.dumps(receipt, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            lines.append("RECEIPT: " + _truncate_utf8(rtxt, 240))
        if pruned_aria:
            lines.append("ARIA: " + _truncate_utf8(pruned_aria, 600))
        if ledger_rows:
            lines.append("LEDGER:")
            for row in ledger_rows:
                s = _truncate_utf8(str(row["summary"] or ""), 180)
                lines.append(f"- t{row['turn']}: {s}")
        text = "\n".join(lines)
        return _truncate_utf8(text, 1800)

    def ingest(
        self,
        session_id: str,
        url: str,
        raw_aria: str,
        *,
        action_receipt: Any = None,
        max_epoch_turns: int = 12,
        max_epoch_tokens: int = 24000,
    ) -> Dict[str, Any]:
        sid = _validate_session_id(session_id)
        safe_url = self._safe_text(url or "")
        safe_receipt = self._safe_obj(action_receipt) if action_receipt is not None else None

        pruned, nodes, interactive_count = canonicalize_aria(raw_aria or "")
        if self.zone == "cloud":
            pruned = self._safe_text(pruned)
            nodes = self._safe_nodes(nodes)
        safe_raw = self._safe_text(raw_aria or "")

        now = _utc_now()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (sid,)
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO sessions(session_id, epoch, turn_count, est_tokens, url, last_nodes_json, updated_at) "
                    "VALUES (?, 1, 0, 0, NULL, NULL, ?)",
                    (sid, now),
                )
                epoch = 1
                turn_count = 0
                est_tokens = 0
                last_nodes_json = None
            else:
                epoch = int(row["epoch"])
                turn_count = int(row["turn_count"])
                est_tokens = int(row["est_tokens"])
                last_nodes_json = row["last_nodes_json"]

            prev_nodes: Optional[List[Dict[str, str]]] = None
            if last_nodes_json:
                try:
                    prev_nodes = json.loads(last_nodes_json)
                except Exception:
                    prev_nodes = None

            if prev_nodes is None:
                delta = _truncate_utf8(pruned, 1536)
            else:
                delta = semantic_aria_diff(prev_nodes, nodes, max_bytes=1536)
            delta = self._safe_text(delta)

            receipt_txt = (
                json.dumps(safe_receipt, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
                if safe_receipt is not None
                else ""
            )
            delta_tokens = _est_tokens(delta) + _est_tokens(receipt_txt)

            cur = conn.execute(
                "INSERT INTO snapshots(session_id, url, content, pruned_aria, interactive_count, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (sid, safe_url, safe_raw, pruned, interactive_count, now),
            )
            snap_id = cur.lastrowid
            conn.execute(
                "INSERT INTO snapshots_fts(rowid, content, url) VALUES (?, ?, ?)",
                (snap_id, safe_raw, safe_url),
            )

            summary = _truncate_utf8(
                f"{safe_url} | {delta}".replace("\n", " "), 260
            )
            receipt_json = receipt_txt or None

            boundary = (turn_count >= max_epoch_turns) or (
                est_tokens + delta_tokens > max_epoch_tokens
            )

            if boundary:
                ledger_rows = conn.execute(
                    "SELECT turn, summary FROM epoch_ledger WHERE session_id = ? AND epoch = ? ORDER BY id ASC",
                    (sid, epoch),
                ).fetchall()
                checkpoint = self._build_checkpoint(
                    sid, epoch, safe_url, safe_receipt, pruned, ledger_rows
                )
                checkpoint = self._safe_text(checkpoint)
                checkpoint_tokens = _est_tokens(checkpoint)
                new_epoch = epoch + 1
                conn.execute(
                    "UPDATE sessions SET epoch = ?, turn_count = 1, est_tokens = ?, url = ?, "
                    "last_nodes_json = ?, updated_at = ? WHERE session_id = ?",
                    (
                        new_epoch,
                        checkpoint_tokens,
                        safe_url,
                        json.dumps(nodes, ensure_ascii=False),
                        now,
                        sid,
                    ),
                )
                conn.execute(
                    "INSERT INTO epoch_ledger(session_id, epoch, turn, url, summary, receipt_json, created_at) "
                    "VALUES (?, ?, 1, ?, ?, ?, ?)",
                    (sid, new_epoch, safe_url, summary, receipt_json, now),
                )
                return {
                    "ok": True,
                    "zone": self.zone,
                    "session_id": sid,
                    "epoch": new_epoch,
                    "turn_count": 1,
                    "est_tokens": checkpoint_tokens,
                    "epoch_reset": True,
                    "url": safe_url,
                    "interactive_count": interactive_count,
                    "suggest_vision": interactive_count == 0,
                    "delta": delta,
                    "receipt": safe_receipt,
                    "checkpoint": checkpoint,
                }

            new_turn = turn_count + 1
            new_est = est_tokens + delta_tokens
            conn.execute(
                "UPDATE sessions SET turn_count = ?, est_tokens = ?, url = ?, "
                "last_nodes_json = ?, updated_at = ? WHERE session_id = ?",
                (new_turn, new_est, safe_url, json.dumps(nodes, ensure_ascii=False), now, sid),
            )
            conn.execute(
                "INSERT INTO epoch_ledger(session_id, epoch, turn, url, summary, receipt_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (sid, epoch, new_turn, safe_url, summary, receipt_json, now),
            )
            return {
                "ok": True,
                "zone": self.zone,
                "session_id": sid,
                "epoch": epoch,
                "turn_count": new_turn,
                "est_tokens": new_est,
                "epoch_reset": False,
                "url": safe_url,
                "interactive_count": interactive_count,
                "suggest_vision": interactive_count == 0,
                "delta": delta,
                "receipt": safe_receipt,
            }

    def query(self, session_id: str, q: str, limit: int = 5) -> Dict[str, Any]:
        sid = _validate_session_id(session_id)
        lim = max(1, int(limit))
        hits: List[Dict[str, Any]] = []
        fts_q = _sanitize_fts_query(q or "")
        with self._connect() as conn:
            if fts_q:
                rows = conn.execute(
                    """
                    SELECT s.id, s.session_id, s.url, s.content, s.pruned_aria, bm25(snapshots_fts) AS rank
                    FROM snapshots_fts
                    JOIN snapshots s ON s.id = snapshots_fts.rowid
                    WHERE snapshots_fts MATCH ? AND s.session_id = ?
                    ORDER BY rank ASC
                    LIMIT ?
                    """,
                    (fts_q, sid, lim),
                ).fetchall()
                for r in rows:
                    excerpt = r["pruned_aria"] or r["content"]
                    excerpt = _truncate_utf8(str(excerpt).replace("\n", " "), 240)
                    hits.append(
                        {
                            "snapshot_id": int(r["id"]),
                            "url": self._safe_text(str(r["url"])),
                            "score": round(float(r["rank"]), 5),
                            "excerpt": self._safe_text(excerpt),
                        }
                    )
            if not hits:
                tokens = re.findall(r"[A-Za-z0-9_가-힣]{2,}", q or "")
                if tokens:
                    clauses = []
                    params: List[Any] = [sid]
                    for tok in tokens[:8]:
                        like = f"%{tok}%"
                        clauses.append("(content LIKE ? OR url LIKE ? OR pruned_aria LIKE ?)")
                        params.extend([like, like, like])
                    params.append(lim)
                    rows = conn.execute(
                        f"SELECT id, url, content, pruned_aria FROM snapshots "
                        f"WHERE session_id = ? AND ({' OR '.join(clauses)}) ORDER BY id ASC LIMIT ?",
                        tuple(params),
                    ).fetchall()
                    for idx, r in enumerate(rows):
                        excerpt = r["pruned_aria"] or r["content"]
                        excerpt = _truncate_utf8(str(excerpt).replace("\n", " "), 240)
                        hits.append(
                            {
                                "snapshot_id": int(r["id"]),
                                "url": self._safe_text(str(r["url"])),
                                "score": float(max(0.0, 0.1 - idx * 0.01)),
                                "excerpt": self._safe_text(excerpt),
                            }
                        )
        return {
            "ok": True,
            "zone": self.zone,
            "session_id": sid,
            "query": q,
            "hit_count": len(hits),
            "hits": hits[:lim],
        }

    def checkpoint(self, session_id: str) -> Dict[str, Any]:
        sid = _validate_session_id(session_id)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (sid,)
            ).fetchone()
            if row is None:
                return {
                    "ok": False,
                    "zone": self.zone,
                    "session_id": sid,
                    "error": "session not found",
                }
            epoch = int(row["epoch"])
            ledger_rows = conn.execute(
                "SELECT turn, summary FROM epoch_ledger WHERE session_id = ? AND epoch = ? ORDER BY id ASC",
                (sid, epoch),
            ).fetchall()
            snap = conn.execute(
                "SELECT url, pruned_aria FROM snapshots WHERE session_id = ? ORDER BY id DESC LIMIT 1",
                (sid,),
            ).fetchone()
            led = conn.execute(
                "SELECT receipt_json FROM epoch_ledger WHERE session_id = ? AND epoch = ? ORDER BY id DESC LIMIT 1",
                (sid, epoch),
            ).fetchone()
            receipt = None
            if led and led["receipt_json"]:
                try:
                    receipt = json.loads(led["receipt_json"])
                except Exception:
                    receipt = None
            url = self._safe_text(str(row["url"] or (snap["url"] if snap else "")))
            pruned = self._safe_text(str(snap["pruned_aria"] if snap else ""))
            cp = self._safe_text(
                self._build_checkpoint(sid, epoch, url, receipt, pruned, ledger_rows)
            )
            return {
                "ok": True,
                "zone": self.zone,
                "session_id": sid,
                "epoch": epoch,
                "turn_count": int(row["turn_count"]),
                "checkpoint": cp,
                "checkpoint_tokens": _est_tokens(cp),
            }

    def stats(self) -> Dict[str, Any]:
        with self._connect() as conn:
            sessions = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
            snapshots = conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
            ledger = conn.execute("SELECT COUNT(*) FROM epoch_ledger").fetchone()[0]
        return {
            "ok": True,
            "zone": self.zone,
            "sessions": int(sessions),
            "snapshots": int(snapshots),
            "ledger_entries": int(ledger),
        }

    def purge(self, session_id: str) -> Dict[str, Any]:
        sid = _validate_session_id(session_id)
        with self._connect() as conn:
            snap_ids = [
                int(r["id"])
                for r in conn.execute(
                    "SELECT id FROM snapshots WHERE session_id = ?", (sid,)
                ).fetchall()
            ]
            for snap_id in snap_ids:
                conn.execute("DELETE FROM snapshots_fts WHERE rowid = ?", (snap_id,))
            deleted_snapshots = conn.execute(
                "DELETE FROM snapshots WHERE session_id = ?", (sid,)
            ).rowcount
            deleted_ledger = conn.execute(
                "DELETE FROM epoch_ledger WHERE session_id = ?", (sid,)
            ).rowcount
            deleted_sessions = conn.execute(
                "DELETE FROM sessions WHERE session_id = ?", (sid,)
            ).rowcount
        return {
            "ok": True,
            "zone": self.zone,
            "session_id": sid,
            "deleted_sessions": int(deleted_sessions),
            "deleted_snapshots": int(deleted_snapshots),
            "deleted_ledger": int(deleted_ledger),
        }
