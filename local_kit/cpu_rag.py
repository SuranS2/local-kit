"""8845HS CPU-only Hybrid Local RAG (SQLite FTS5 BM25 + CPU Embedding num_gpu=0 -> 0 MB VRAM)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import pathlib
import re
import sqlite3
import struct
import urllib.request
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from local_kit.config import LocalKitConfig, redact_text, validate_loopback_url

EmbedPostFn = Callable[[str, Dict[str, Any], int], Dict[str, Any]]

SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
    ".next", ".cache", ".lk_state", ".oag_state", ".edge-profile",
}
INDEXABLE_TEXT_EXTS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".json", ".toml", ".yaml", ".yml",
    ".md", ".txt", ".ps1", ".sh", ".cmd", ".bat", ".go", ".rs", ".java", ".kt", ".c", ".cpp",
    ".h", ".hpp", ".cs", ".sql", ".html", ".css", ".scss", ".xml", ".ini", ".cfg",
}
INDEXABLE_DOC_EXTS = {".pdf", ".docx"}


def _default_embed_post(url: str, payload: Dict[str, Any], timeout: int = 60) -> Dict[str, Any]:
    validate_loopback_url(url, "cpu_rag.embed_url")
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _pack_vec(vec: List[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def _unpack_vec(blob: bytes) -> List[float]:
    count = len(blob) // 4
    return list(struct.unpack(f"<{count}f", blob)) if count > 0 else []


def _cosine_sim(a: List[float], b: List[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0.0 and nb > 0.0 else 0.0


_KO_PARTICLE_RE = re.compile(r"(?:에서|으로|까지|부터|처럼|보다|은|는|이|가|을|를|에|의|로|와|과|도|만)$")


def _sanitize_fts_query(query: str) -> str:
    raw_tokens = re.findall(r"[A-Za-z0-9_가-힣]{2,}", query)
    if not raw_tokens:
        return ""
    expanded: List[str] = []
    seen = set()

    def _add(tok: str) -> None:
        key = tok.lower()
        if len(tok) >= 2 and key not in seen:
            seen.add(key)
            expanded.append(tok)

    for tok in raw_tokens:
        _add(tok)
        # Split snake_case / camelCase code identifiers into searchable parts
        if "_" in tok or (any(c.islower() for c in tok) and any(c.isupper() for c in tok)):
            parts = re.findall(r"[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|[0-9]+|[가-힣]+", tok)
            for part in parts:
                _add(part)
        # Strip common Korean trailing particles (keep original + stem)
        if re.search(r"[가-힣]", tok) and len(tok) >= 3:
            stem = _KO_PARTICLE_RE.sub("", tok)
            if len(stem) >= 2 and stem != tok:
                _add(stem)

    return " OR ".join(f'"{t}"' for t in expanded[:16])


def extract_document_segments(file_path: pathlib.Path, *, chunk_lines: int = 60, overlap_lines: int = 12) -> List[Tuple[str, str]]:
    """Return list of (locator, text) segments with line ranges or PDF page citations."""
    suffix = file_path.suffix.lower()
    segments: List[Tuple[str, str]] = []

    if suffix == ".pdf":
        try:
            import fitz  # PyMuPDF

            doc = fitz.open(str(file_path))
            for idx, page in enumerate(doc, start=1):
                txt = (page.get_text("text") or "").strip()
                if txt:
                    segments.append((f"p.{idx}", txt))
            doc.close()
            return segments
        except ImportError:
            from pypdf import PdfReader

            reader = PdfReader(str(file_path))
            for idx, page in enumerate(reader.pages, start=1):
                txt = (page.extract_text() or "").strip()
                if txt:
                    segments.append((f"p.{idx}", txt))
            return segments

    if suffix == ".docx":
        import docx

        document = docx.Document(str(file_path))
        paras = [p.text.strip() for p in document.paragraphs if p.text.strip()]
        step = max(1, chunk_lines - overlap_lines)
        for i in range(0, len(paras), step):
            block = "\n".join(paras[i : i + chunk_lines])
            if block:
                segments.append((f"para {i + 1}-{min(len(paras), i + chunk_lines)}", block))
        return segments

    raw = file_path.read_text(encoding="utf-8", errors="replace")
    lines = raw.splitlines()
    if not lines:
        return []
    step = max(1, chunk_lines - overlap_lines)
    for start in range(0, len(lines), step):
        end = min(len(lines), start + chunk_lines)
        block = "\n".join(lines[start:end]).strip()
        if block:
            segments.append((f"L{start + 1}-L{end}", block))
        if end >= len(lines):
            break
    return segments


class CpuRagStore:
    """SQLite FTS5 (BM25) + 8845HS CPU-only embedding store (strictly num_gpu=0)."""

    def __init__(
        self,
        config: Optional[LocalKitConfig] = None,
        embed_post_fn: Optional[EmbedPostFn] = None,
    ) -> None:
        self.config = config or LocalKitConfig.load()
        self.db_path = self.config.cpu_rag.db_path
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
                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_path TEXT NOT NULL,
                    locator TEXT NOT NULL,
                    content TEXT NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    is_sensitive INTEGER NOT NULL DEFAULT 0,
                    embedding BLOB
                );
                CREATE INDEX IF NOT EXISTS idx_chunks_source ON chunks(source_path);
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    content,
                    source_path,
                    locator,
                    content='chunks',
                    content_rowid='id'
                );
                CREATE TABLE IF NOT EXISTS indexed_files (
                    source_path TEXT PRIMARY KEY,
                    mtime_ns INTEGER NOT NULL,
                    file_size INTEGER NOT NULL,
                    has_vectors INTEGER NOT NULL DEFAULT 0
                );
                """
            )

    def _embed_texts_cpu(self, texts: List[str]) -> Optional[List[List[float]]]:
        """Request embeddings strictly on CPU (`num_gpu: 0`) so 4060 VRAM stays untouched."""
        if not texts:
            return []
        payload = {
            "model": self.config.cpu_rag.embed_model,
            "input": texts,
            "options": {"num_gpu": 0, "num_ctx": 4096},
        }
        try:
            resp = self.embed_post_fn(self.config.cpu_rag.embed_url, payload, 60)
            embs = resp.get("embeddings")
            if isinstance(embs, list) and len(embs) == len(texts):
                return embs
        except Exception:
            return None
        return None

    def _collect_files(self, target: pathlib.Path, *, include_sensitive: bool) -> List[pathlib.Path]:
        if target.is_file():
            return [target]
        files: List[pathlib.Path] = []
        for p in target.rglob("*"):
            if not p.is_file():
                continue
            if any(part in SKIP_DIRS for part in p.parts):
                continue
            suf = p.suffix.lower()
            is_sens, _ = self.config.is_sensitive_path(str(p))
            if is_sens and not include_sensitive:
                continue
            if not is_sens and suf not in INDEXABLE_TEXT_EXTS and suf not in INDEXABLE_DOC_EXTS:
                continue
            if is_sens and suf in (".sqlite", ".sqlite3", ".db", ".pfx", ".p12", ".kdbx", ".jks", ".keystore", ".der"):
                continue
            if p.stat().st_size > 15 * 1024 * 1024:
                continue
            files.append(p)
        return files

    def index_path(
        self,
        target_path: str,
        *,
        include_sensitive: bool = False,
        force: bool = False,
    ) -> Dict[str, Any]:
        target = pathlib.Path(target_path).expanduser().resolve()
        if not target.exists():
            return {"ok": False, "error": f"Path not found: {target}"}

        files = self._collect_files(target, include_sensitive=include_sensitive or target.is_file())
        indexed_files = 0
        skipped_files = 0
        pruned_files = 0
        indexed_chunks = 0
        used_cpu_embeddings = False

        with self._connect() as conn:
            # Prune deleted files under target directory so stale chunks don't pollute retrieval
            if target.is_dir():
                target_prefix = str(target).rstrip("\\/") + "\\"
                target_prefix_posix = str(target).replace("\\", "/").rstrip("/") + "/"
                live_paths = {str(p) for p in files}
                tracked = [
                    r["source_path"]
                    for r in conn.execute("SELECT DISTINCT source_path FROM chunks").fetchall()
                ]
                for sp in tracked:
                    sp_norm = sp.replace("\\", "/")
                    if (sp.startswith(target_prefix) or sp_norm.startswith(target_prefix_posix)) and sp not in live_paths:
                        old_ids = [r["id"] for r in conn.execute("SELECT id FROM chunks WHERE source_path = ?", (sp,))]
                        for oid in old_ids:
                            conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (oid,))
                        conn.execute("DELETE FROM chunks WHERE source_path = ?", (sp,))
                        conn.execute("DELETE FROM indexed_files WHERE source_path = ?", (sp,))
                        pruned_files += 1

            for fpath in files:
                st = fpath.stat()
                sp = str(fpath)
                if not force:
                    meta = conn.execute(
                        "SELECT mtime_ns, file_size, has_vectors FROM indexed_files WHERE source_path = ?",
                        (sp,),
                    ).fetchone()
                    if meta and int(meta["mtime_ns"]) == st.st_mtime_ns and int(meta["file_size"]) == st.st_size and int(meta["has_vectors"]) == 1:
                        skipped_files += 1
                        used_cpu_embeddings = True
                        continue

                try:
                    segments = extract_document_segments(
                        fpath,
                        chunk_lines=self.config.cpu_rag.chunk_lines,
                        overlap_lines=self.config.cpu_rag.overlap_lines,
                    )
                except Exception:
                    continue
                if not segments:
                    continue

                is_sens_path, _ = self.config.is_sensitive_path(sp)
                # Replace prior chunks for this file cleanly
                old_ids = [r["id"] for r in conn.execute("SELECT id FROM chunks WHERE source_path = ?", (sp,))]
                for oid in old_ids:
                    conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (oid,))
                conn.execute("DELETE FROM chunks WHERE source_path = ?", (sp,))

                texts = [seg[1] for seg in segments]
                vectors = self._embed_texts_cpu(texts)
                file_has_vecs = 1 if vectors is not None else 0
                if vectors is not None:
                    used_cpu_embeddings = True

                for idx, (loc, text) in enumerate(segments):
                    is_sens_txt, _ = self.config.is_sensitive_text(text)
                    is_sens = 1 if (is_sens_path or is_sens_txt) else 0
                    safe_text, _ = redact_text(text) if is_sens else (text, [])
                    sha = hashlib.sha256(safe_text.encode("utf-8", errors="ignore")).hexdigest()
                    blob = _pack_vec(vectors[idx]) if vectors and vectors[idx] else None
                    cur = conn.execute(
                        "INSERT INTO chunks(source_path, locator, content, content_sha256, is_sensitive, embedding) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (sp, loc, safe_text, sha, is_sens, blob),
                    )
                    rowid = cur.lastrowid
                    conn.execute(
                        "INSERT INTO chunks_fts(rowid, content, source_path, locator) VALUES (?, ?, ?, ?)",
                        (rowid, safe_text, sp, loc),
                    )
                    indexed_chunks += 1
                conn.execute(
                    "INSERT INTO indexed_files(source_path, mtime_ns, file_size, has_vectors) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(source_path) DO UPDATE SET mtime_ns=excluded.mtime_ns, file_size=excluded.file_size, has_vectors=excluded.has_vectors",
                    (sp, st.st_mtime_ns, st.st_size, file_has_vecs),
                )
                indexed_files += 1

        return {
            "ok": True,
            "target": str(target),
            "indexed_files": indexed_files,
            "skipped_files": skipped_files,
            "pruned_files": pruned_files,
            "indexed_chunks": indexed_chunks,
            "embedding_mode": "cpu-hybrid(bm25+vector,num_gpu=0)" if used_cpu_embeddings else "cpu-bm25-only",
            "db_path": str(self.db_path),
        }

    def query(
        self,
        question: str,
        *,
        top_k: int = 6,
        include_sensitive: bool = True,
    ) -> Dict[str, Any]:
        """Hybrid RRF retrieval (BM25 + CPU cosine similarity) with source/line citations."""
        fts_q = _sanitize_fts_query(question)
        rrf_scores: Dict[int, float] = {}
        rows_by_id: Dict[int, sqlite3.Row] = {}

        with self._connect() as conn:
            # 1. BM25 lexical retrieval
            if fts_q:
                bm25_rows = conn.execute(
                    """
                    SELECT c.id, c.source_path, c.locator, c.content, c.is_sensitive, bm25(chunks_fts) AS rank
                    FROM chunks_fts
                    JOIN chunks c ON c.id = chunks_fts.rowid
                    WHERE chunks_fts MATCH ?
                    ORDER BY rank ASC
                    LIMIT ?
                    """,
                    (fts_q, max(top_k * 3, 20)),
                ).fetchall()
                for rank_idx, row in enumerate(bm25_rows, start=1):
                    if not include_sensitive and row["is_sensitive"]:
                        continue
                    cid = int(row["id"])
                    rows_by_id[cid] = row
                    rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (60.0 + rank_idx)

            # 2. CPU-only semantic vector retrieval
            q_vecs = self._embed_texts_cpu([question])
            used_vector = False
            if q_vecs and q_vecs[0]:
                used_vector = True
                q_vec = q_vecs[0]
                vec_candidates: List[Tuple[float, sqlite3.Row]] = []
                for row in conn.execute(
                    "SELECT id, source_path, locator, content, is_sensitive, embedding FROM chunks WHERE embedding IS NOT NULL"
                ):
                    if not include_sensitive and row["is_sensitive"]:
                        continue
                    sim = _cosine_sim(q_vec, _unpack_vec(row["embedding"]))
                    if sim > 0.15:
                        vec_candidates.append((sim, row))
                vec_candidates.sort(key=lambda item: item[0], reverse=True)
                for rank_idx, (_, row) in enumerate(vec_candidates[: max(top_k * 3, 20)], start=1):
                    cid = int(row["id"])
                    rows_by_id[cid] = row
                    rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (60.0 + rank_idx)

        ranked_ids = sorted(rrf_scores.keys(), key=lambda cid: rrf_scores[cid], reverse=True)[:top_k]
        hits: List[Dict[str, Any]] = []
        any_sensitive = False
        for cid in ranked_ids:
            row = rows_by_id[cid]
            if row["is_sensitive"]:
                any_sensitive = True
            hits.append(
                {
                    "citation": f"{pathlib.Path(row['source_path']).name}:{row['locator']}",
                    "source_path": row["source_path"],
                    "locator": row["locator"],
                    "is_sensitive": bool(row["is_sensitive"]),
                    "score": round(rrf_scores[cid], 5),
                    "excerpt": row["content"],
                }
            )

        return {
            "ok": True,
            "query": question,
            "retrieval_mode": "cpu-hybrid(bm25+vector,num_gpu=0)" if used_vector else "cpu-bm25",
            "contains_sensitive": any_sensitive,
            "hit_count": len(hits),
            "hits": hits,
            "grounding_rule": "Cite exact source_path:locator. If absent from hits, return NOT_FOUND_IN_CONTEXT.",
        }

    def stats(self) -> Dict[str, Any]:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            files = conn.execute("SELECT COUNT(DISTINCT source_path) FROM chunks").fetchone()[0]
            with_vec = conn.execute("SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL").fetchone()[0]
            sens = conn.execute("SELECT COUNT(*) FROM chunks WHERE is_sensitive = 1").fetchone()[0]
        return {
            "ok": True,
            "db_path": str(self.db_path),
            "indexed_files": files,
            "indexed_chunks": total,
            "vector_chunks": with_vec,
            "sensitive_chunks": sens,
            "embed_model": self.config.cpu_rag.embed_model,
            "num_gpu": self.config.cpu_rag.num_gpu,
        }
