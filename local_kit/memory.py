"""Zero-extra-VRAM Agent Memory & Browser Site Playbook store (`lk mem`).

Reuses SQLite FTS5 (BM25) + 8845HS CPU-only embeddings (`num_gpu=0`) and deterministic redaction
so Orca, Herdr, T3 Code, agy, pi, opencode, claude, and codex share persistent working memory
without adding an extra RAM-hungry daemon or leaking credentials.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import pathlib
import sqlite3
from typing import Any, Dict, Iterator, List, Optional, Tuple

from local_kit.config import LocalKitConfig, redact_text
from local_kit.cpu_rag import (
    EmbedPostFn,
    _cosine_sim,
    _default_embed_post,
    _pack_vec,
    _sanitize_fts_query,
    _unpack_vec,
)

VALID_CATEGORIES = ("playbook", "decision", "handoff", "note")


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


class AgentMemoryStore:
    """Persistent agent memory with hybrid BM25 + CPU vector recall and MEMORY.md export."""

    def __init__(
        self,
        config: Optional[LocalKitConfig] = None,
        *,
        db_path: Optional[pathlib.Path] = None,
        embed_post_fn: Optional[EmbedPostFn] = None,
    ) -> None:
        self.config = config or LocalKitConfig.load()
        self.db_path = pathlib.Path(db_path) if db_path else (self.config.cpu_rag.db_path.parent / "memory.sqlite")
        self.embed_post_fn = embed_post_fn or _default_embed_post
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
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL DEFAULT 'note',
                    domain TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    source_agent TEXT NOT NULL DEFAULT 'local',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    embedding BLOB
                );
                CREATE INDEX IF NOT EXISTS idx_mem_cat_dom ON memories(category, domain);
                CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                    title,
                    content,
                    domain,
                    tags_json,
                    content='memories',
                    content_rowid='id'
                );
                """
            )

    def _embed_cpu(self, text: str) -> Optional[List[float]]:
        payload = {
            "model": self.config.cpu_rag.embed_model,
            "input": [text],
            "options": {"num_gpu": 0, "num_ctx": 4096},
        }
        try:
            resp = self.embed_post_fn(self.config.cpu_rag.embed_url, payload, 60)
            embs = resp.get("embeddings")
            if isinstance(embs, list) and embs and isinstance(embs[0], list):
                return embs[0]
        except Exception:
            return None
        return None

    def save(
        self,
        title: str,
        content: str,
        *,
        category: str = "note",
        domain: str = "",
        tags: Optional[List[str]] = None,
        source_agent: str = "local",
    ) -> Dict[str, Any]:
        cat = (category or "note").strip().lower()
        if cat not in VALID_CATEGORIES:
            raise ValueError(f"Unsupported category {cat!r}; allowed: {VALID_CATEGORIES}")
        dom = (domain or "").strip().lower()
        safe_title, r1 = redact_text((title or "").strip())
        safe_content, r2 = redact_text((content or "").strip())
        if not safe_title or not safe_content:
            raise ValueError("Both title and content are required.")

        clean_tags = sorted({t.strip().lower() for t in (tags or []) if t.strip()})
        tags_json = json.dumps(clean_tags, ensure_ascii=False)
        now = _utc_now()
        embed_input = f"[{cat}] {dom} {safe_title}\n{safe_content}"
        vec = self._embed_cpu(embed_input)
        blob = _pack_vec(vec) if vec else None

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM memories WHERE category = ? AND domain = ? AND title = ?",
                (cat, dom, safe_title),
            ).fetchone()
            if existing:
                mid = int(existing["id"])
                conn.execute("DELETE FROM memories_fts WHERE rowid = ?", (mid,))
                conn.execute(
                    "UPDATE memories SET content = ?, tags_json = ?, source_agent = ?, updated_at = ?, embedding = ? WHERE id = ?",
                    (safe_content, tags_json, source_agent, now, blob, mid),
                )
                action = "updated"
            else:
                cur = conn.execute(
                    "INSERT INTO memories(category, domain, title, content, tags_json, source_agent, created_at, updated_at, embedding) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (cat, dom, safe_title, safe_content, tags_json, source_agent, now, now, blob),
                )
                mid = int(cur.lastrowid)
                action = "created"

            conn.execute(
                "INSERT INTO memories_fts(rowid, title, content, domain, tags_json) VALUES (?, ?, ?, ?, ?)",
                (mid, safe_title, safe_content, dom, tags_json),
            )

        return {
            "ok": True,
            "action": action,
            "id": mid,
            "category": cat,
            "domain": dom,
            "title": safe_title,
            "tags": clean_tags,
            "embedded_on_cpu": vec is not None,
            "redacted_rules": sorted(set(r1 + r2)),
        }

    def recall(
        self,
        query: str,
        *,
        top_k: int = 5,
        category: Optional[str] = None,
        domain: Optional[str] = None,
    ) -> Dict[str, Any]:
        cat_filter = (category or "").strip().lower() or None
        dom_filter = (domain or "").strip().lower() or None
        fts_q = _sanitize_fts_query(query)
        rrf: Dict[int, float] = {}
        rows: Dict[int, sqlite3.Row] = {}

        with self._connect() as conn:
            if fts_q:
                bm25 = conn.execute(
                    """
                    SELECT m.*, bm25(memories_fts) AS rank
                    FROM memories_fts
                    JOIN memories m ON m.id = memories_fts.rowid
                    WHERE memories_fts MATCH ?
                    ORDER BY rank ASC
                    LIMIT ?
                    """,
                    (fts_q, max(top_k * 4, 20)),
                ).fetchall()
                for idx, row in enumerate(bm25, start=1):
                    if cat_filter and row["category"] != cat_filter:
                        continue
                    if dom_filter and dom_filter not in row["domain"]:
                        continue
                    mid = int(row["id"])
                    rows[mid] = row
                    rrf[mid] = rrf.get(mid, 0.0) + 1.0 / (60.0 + idx)

            q_vec = self._embed_cpu(query)
            used_vector = False
            if q_vec:
                used_vector = True
                scored: List[Tuple[float, sqlite3.Row]] = []
                for row in conn.execute("SELECT * FROM memories WHERE embedding IS NOT NULL"):
                    if cat_filter and row["category"] != cat_filter:
                        continue
                    if dom_filter and dom_filter not in row["domain"]:
                        continue
                    sim = _cosine_sim(q_vec, _unpack_vec(row["embedding"]))
                    if sim > 0.15:
                        scored.append((sim, row))
                scored.sort(key=lambda x: x[0], reverse=True)
                for idx, (_, row) in enumerate(scored[: max(top_k * 4, 20)], start=1):
                    mid = int(row["id"])
                    rows[mid] = row
                    rrf[mid] = rrf.get(mid, 0.0) + 1.0 / (60.0 + idx)

        ranked = sorted(rrf.keys(), key=lambda mid: rrf[mid], reverse=True)[:top_k]
        hits = [
            {
                "id": int(rows[mid]["id"]),
                "category": rows[mid]["category"],
                "domain": rows[mid]["domain"],
                "title": rows[mid]["title"],
                "content": rows[mid]["content"],
                "tags": json.loads(rows[mid]["tags_json"] or "[]"),
                "updated_at": rows[mid]["updated_at"],
                "score": round(rrf[mid], 5),
            }
            for mid in ranked
        ]
        return {
            "ok": True,
            "query": query,
            "mode": "cpu-hybrid(bm25+vector,num_gpu=0)" if used_vector else "cpu-bm25",
            "hit_count": len(hits),
            "hits": hits,
        }

    def list_recent(
        self,
        *,
        limit: int = 20,
        category: Optional[str] = None,
        domain: Optional[str] = None,
    ) -> Dict[str, Any]:
        clauses: List[str] = []
        params: List[Any] = []
        if category:
            clauses.append("category = ?")
            params.append(category.strip().lower())
        if domain:
            clauses.append("domain LIKE ?")
            params.append(f"%{domain.strip().lower()}%")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._connect() as conn:
            found = conn.execute(
                f"SELECT id, category, domain, title, content, tags_json, source_agent, updated_at "
                f"FROM memories {where} ORDER BY updated_at DESC LIMIT ?",
                params,
            ).fetchall()
        items = [
            {
                "id": int(r["id"]),
                "category": r["category"],
                "domain": r["domain"],
                "title": r["title"],
                "content": r["content"],
                "tags": json.loads(r["tags_json"] or "[]"),
                "source_agent": r["source_agent"],
                "updated_at": r["updated_at"],
            }
            for r in found
        ]
        return {"ok": True, "count": len(items), "items": items}

    def delete(self, mem_id: int) -> Dict[str, Any]:
        with self._connect() as conn:
            conn.execute("DELETE FROM memories_fts WHERE rowid = ?", (mem_id,))
            cur = conn.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
        return {"ok": cur.rowcount > 0, "deleted_id": mem_id}

    def export_markdown(self, output_path: str | pathlib.Path, *, limit: int = 40) -> Dict[str, Any]:
        """Write a compact MEMORY.md snapshot for Orca/Herdr/T3/agy/pi/opencode agents."""
        items = self.list_recent(limit=limit)["items"]
        grouped: Dict[str, List[Dict[str, Any]]] = {c: [] for c in VALID_CATEGORIES}
        for it in items:
            grouped.setdefault(it["category"], []).append(it)

        lines = [
            "# Agent Working Memory (Auto-Generated by `lk mem export`)",
            "",
            "> Redacted on-device snapshot shared across Orca, Herdr, T3 Code, `agy`, `pi`, and `opencode`.",
            "",
        ]
        headers = {
            "playbook": "## Browser & Tool Playbooks",
            "decision": "## Architecture Decisions",
            "handoff": "## Recent Worker Handoffs",
            "note": "## General Notes",
        }
        for cat in VALID_CATEGORIES:
            entries = grouped.get(cat) or []
            if not entries:
                continue
            lines.append(headers[cat])
            for e in entries:
                dom = f" (`{e['domain']}`)" if e["domain"] else ""
                lines.append(f"- **{e['title']}**{dom}: {e['content']}")
            lines.append("")

        out_p = pathlib.Path(output_path).expanduser().resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
        return {"ok": True, "output_path": str(out_p), "exported_count": len(items)}

    def stats(self) -> Dict[str, Any]:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            playbooks = conn.execute("SELECT COUNT(*) FROM memories WHERE category = 'playbook'").fetchone()[0]
            with_vec = conn.execute("SELECT COUNT(*) FROM memories WHERE embedding IS NOT NULL").fetchone()[0]
        return {
            "ok": True,
            "db_path": str(self.db_path),
            "total_memories": total,
            "browser_playbooks": playbooks,
            "vector_memories": with_vec,
        }
