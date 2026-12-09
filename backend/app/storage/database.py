"""Async SQLite persistence layer for SciTrace reviews and paper metadata."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import aiosqlite

from app.config import settings
from app.domain.enums import ReviewStatus
from app.domain.schemas import PaperMetadata, ReviewResult


def _utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def normalize_doi(doi: Optional[str]) -> Optional[str]:
    """Normalize a DOI string by removing URL prefixes and lowercasing."""
    if not doi:
        return None
    cleaned = doi.strip()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/", "doi:"):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix) :]
            break
    cleaned = cleaned.strip().lower()
    return cleaned or None


def normalize_arxiv_id(arxiv_id: Optional[str]) -> Optional[str]:
    """Normalize an arXiv identifier by stripping URL or `arXiv:` prefixes."""
    if not arxiv_id:
        return None
    cleaned = arxiv_id.strip()
    for prefix in ("https://arxiv.org/abs/", "http://arxiv.org/abs/", "https://arxiv.org/pdf/", "arxiv:"):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix) :]
            break
    cleaned = cleaned.removesuffix(".pdf").strip()
    return cleaned or None


class Database:
    """Lightweight async SQLite repository using a single local `.db` file."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else settings.sqlite_path

    def _connect(self) -> aiosqlite.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        return aiosqlite.connect(self.db_path)

    async def init_db(self) -> None:
        """Create required SQLite tables and indexes if they do not exist."""
        async with self._connect() as conn:
            await conn.execute("PRAGMA journal_mode=WAL;")
            await conn.execute("PRAGMA foreign_keys=ON;")
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS reviews (
                    review_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    title TEXT,
                    root_paper_json TEXT,
                    result_json TEXT,
                    pdf_path TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    error TEXT
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS papers (
                    paper_id TEXT PRIMARY KEY,
                    doi TEXT,
                    arxiv_id TEXT,
                    metadata_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS batches (
                    batch_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_reviews_created_at ON reviews(created_at DESC);")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_papers_doi ON papers(doi);")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_papers_arxiv_id ON papers(arxiv_id);")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_batches_created_at ON batches(created_at DESC);")
            await conn.commit()

    async def create_review(
        self,
        review_id: str,
        *,
        title: Optional[str] = None,
        pdf_path: Optional[str] = None,
        status: ReviewStatus = ReviewStatus.PENDING,
        root_paper: Optional[PaperMetadata] = None,
    ) -> ReviewResult:
        """Insert a new review record and return its initial ReviewResult."""
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()
        resolved_title = title or (root_paper.title if root_paper else None)
        root_paper_json = root_paper.model_dump_json() if root_paper else None

        initial = ReviewResult(
            review_id=review_id,
            status=status,
            root_paper=root_paper,
            created_at=now,
        )

        async with self._connect() as conn:
            await conn.execute(
                """
                INSERT INTO reviews (
                    review_id, status, title, root_paper_json, result_json,
                    pdf_path, created_at, updated_at, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    review_id,
                    status.value,
                    resolved_title,
                    root_paper_json,
                    initial.model_dump_json(),
                    pdf_path,
                    now_iso,
                    now_iso,
                    None,
                ),
            )
            await conn.commit()

        return initial

    async def update_review_status(
        self,
        review_id: str,
        status: ReviewStatus,
        *,
        error: Optional[str] = None,
        title: Optional[str] = None,
        root_paper: Optional[PaperMetadata] = None,
        pdf_path: Optional[str] = None,
    ) -> None:
        """Update lifecycle status and optional metadata/error for an active review."""
        now_iso = _utc_now_iso()
        fields: list[str] = ["status = ?", "updated_at = ?"]
        params: list[Any] = [status.value, now_iso]

        if error is not None:
            fields.append("error = ?")
            params.append(error)
        if title is not None:
            fields.append("title = ?")
            params.append(title)
        if root_paper is not None:
            fields.append("root_paper_json = ?")
            params.append(root_paper.model_dump_json())
            if title is None:
                fields.append("title = ?")
                params.append(root_paper.title)
        if pdf_path is not None:
            fields.append("pdf_path = ?")
            params.append(pdf_path)

        params.append(review_id)

        async with self._connect() as conn:
            await conn.execute(
                f"UPDATE reviews SET {', '.join(fields)} WHERE review_id = ?",
                params,
            )
            await conn.commit()

    async def save_review_result(
        self,
        result: ReviewResult,
        *,
        pdf_path: Optional[str] = None,
    ) -> None:
        """Persist or upsert a full ReviewResult snapshot."""
        now_iso = _utc_now_iso()
        created_iso = result.created_at.isoformat()
        title = result.root_paper.title if result.root_paper else None
        root_paper_json = result.root_paper.model_dump_json() if result.root_paper else None
        result_json = result.model_dump_json()

        async with self._connect() as conn:
            await conn.execute(
                """
                INSERT INTO reviews (
                    review_id, status, title, root_paper_json, result_json,
                    pdf_path, created_at, updated_at, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(review_id) DO UPDATE SET
                    status = excluded.status,
                    title = COALESCE(excluded.title, reviews.title),
                    root_paper_json = COALESCE(excluded.root_paper_json, reviews.root_paper_json),
                    result_json = excluded.result_json,
                    pdf_path = COALESCE(excluded.pdf_path, reviews.pdf_path),
                    updated_at = excluded.updated_at,
                    error = excluded.error
                """,
                (
                    result.review_id,
                    result.status.value,
                    title,
                    root_paper_json,
                    result_json,
                    pdf_path,
                    created_iso,
                    now_iso,
                    result.error,
                ),
            )
            await conn.commit()

    async def get_review(self, review_id: str) -> Optional[ReviewResult]:
        """Fetch a single ReviewResult by ID, or None if not found."""
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                """
                SELECT review_id, status, root_paper_json, result_json, created_at, error
                FROM reviews
                WHERE review_id = ?
                """,
                (review_id,),
            ) as cursor:
                row = await cursor.fetchone()

        if row is None:
            return None

        if row["result_json"]:
            parsed = ReviewResult.model_validate_json(row["result_json"])
            parsed.status = ReviewStatus(row["status"])
            if row["error"] is not None:
                parsed.error = row["error"]
            if parsed.root_paper is None and row["root_paper_json"]:
                parsed.root_paper = PaperMetadata.model_validate_json(row["root_paper_json"])
            return parsed

        root_paper = (
            PaperMetadata.model_validate_json(row["root_paper_json"])
            if row["root_paper_json"]
            else None
        )
        return ReviewResult(
            review_id=row["review_id"],
            status=ReviewStatus(row["status"]),
            root_paper=root_paper,
            created_at=datetime.fromisoformat(row["created_at"]),
            error=row["error"],
        )

    async def get_review_pdf_path(self, review_id: str) -> Optional[str]:
        """Return the local PDF file path associated with a review, if any."""
        async with self._connect() as conn:
            async with conn.execute(
                "SELECT pdf_path FROM reviews WHERE review_id = ?",
                (review_id,),
            ) as cursor:
                row = await cursor.fetchone()
        return row[0] if row and row[0] else None

    async def delete_review(self, review_id: str) -> bool:
        """Delete a saved review by ID from SQLite. Returns True if a row was removed."""
        async with self._connect() as conn:
            cursor = await conn.execute(
                "DELETE FROM reviews WHERE review_id = ?",
                (review_id,),
            )
            await conn.commit()
            return (cursor.rowcount or 0) > 0

    async def list_reviews(self, limit: int = 50) -> list[dict[str, Any]]:
        """List recent reviews ordered by creation time descending."""
        async with self._connect() as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                """
                SELECT review_id, status, title, result_json, pdf_path, created_at, updated_at, error
                FROM reviews
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ) as cursor:
                rows = await cursor.fetchall()

        summaries: list[dict[str, Any]] = []
        for row in rows:
            overall_fidelity_score: Optional[float] = None
            claims_count = 0
            if row["result_json"]:
                parsed = ReviewResult.model_validate_json(row["result_json"])
                overall_fidelity_score = parsed.overall_fidelity_score
                claims_count = len(parsed.claims)

            summaries.append(
                {
                    "review_id": row["review_id"],
                    "status": row["status"],
                    "title": row["title"],
                    "overall_fidelity_score": overall_fidelity_score,
                    "claims_count": claims_count,
                    "pdf_path": row["pdf_path"],
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                    "error": row["error"],
                }
            )
        return summaries

    async def upsert_paper(self, paper: PaperMetadata) -> None:
        """Insert or update canonical paper metadata in SQLite."""
        now_iso = _utc_now_iso()
        doi = normalize_doi(paper.doi)
        arxiv_id = normalize_arxiv_id(paper.arxiv_id)

        async with self._connect() as conn:
            await conn.execute(
                """
                INSERT INTO papers (paper_id, doi, arxiv_id, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(paper_id) DO UPDATE SET
                    doi = COALESCE(excluded.doi, papers.doi),
                    arxiv_id = COALESCE(excluded.arxiv_id, papers.arxiv_id),
                    metadata_json = excluded.metadata_json
                """,
                (
                    paper.paper_id,
                    doi,
                    arxiv_id,
                    paper.model_dump_json(),
                    now_iso,
                ),
            )
            await conn.commit()

    async def get_paper(self, paper_id: str) -> Optional[PaperMetadata]:
        """Fetch paper metadata by canonical paper_id."""
        async with self._connect() as conn:
            async with conn.execute(
                "SELECT metadata_json FROM papers WHERE paper_id = ?",
                (paper_id,),
            ) as cursor:
                row = await cursor.fetchone()
        return PaperMetadata.model_validate_json(row[0]) if row else None

    async def get_paper_by_doi(self, doi: str) -> Optional[PaperMetadata]:
        """Fetch paper metadata by normalized DOI."""
        normalized = normalize_doi(doi)
        if not normalized:
            return None

        async with self._connect() as conn:
            async with conn.execute(
                "SELECT metadata_json FROM papers WHERE doi = ? LIMIT 1",
                (normalized,),
            ) as cursor:
                row = await cursor.fetchone()
        return PaperMetadata.model_validate_json(row[0]) if row else None

    async def get_paper_by_arxiv_id(self, arxiv_id: str) -> Optional[PaperMetadata]:
        """Fetch paper metadata by normalized arXiv ID."""
        normalized = normalize_arxiv_id(arxiv_id)
        if not normalized:
            return None

        async with self._connect() as conn:
            async with conn.execute(
                "SELECT metadata_json FROM papers WHERE arxiv_id = ? LIMIT 1",
                (normalized,),
            ) as cursor:
                row = await cursor.fetchone()
        return PaperMetadata.model_validate_json(row[0]) if row else None

    async def save_batch_state(self, batch_id: str, status: str, state_json: str, created_at: str) -> None:
        """Persist or update a serialized BatchStatusResponse snapshot in SQLite."""
        now_iso = _utc_now_iso()
        async with self._connect() as conn:
            await conn.execute(
                """
                INSERT INTO batches (batch_id, status, state_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(batch_id) DO UPDATE SET
                    status = excluded.status,
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (batch_id, status, state_json, created_at, now_iso),
            )
            await conn.commit()

    async def get_batch_state(self, batch_id: str) -> Optional[str]:
        """Fetch serialized BatchStatusResponse JSON for a batch_id, or None."""
        async with self._connect() as conn:
            async with conn.execute(
                "SELECT state_json FROM batches WHERE batch_id = ?",
                (batch_id,),
            ) as cursor:
                row = await cursor.fetchone()
        return str(row[0]) if row else None


db = Database()


async def init_db() -> None:
    await db.init_db()


async def create_review(
    review_id: str,
    *,
    title: Optional[str] = None,
    pdf_path: Optional[str] = None,
    status: ReviewStatus = ReviewStatus.PENDING,
    root_paper: Optional[PaperMetadata] = None,
) -> ReviewResult:
    return await db.create_review(
        review_id,
        title=title,
        pdf_path=pdf_path,
        status=status,
        root_paper=root_paper,
    )


async def update_review_status(
    review_id: str,
    status: ReviewStatus,
    *,
    error: Optional[str] = None,
    title: Optional[str] = None,
    root_paper: Optional[PaperMetadata] = None,
    pdf_path: Optional[str] = None,
) -> None:
    await db.update_review_status(
        review_id,
        status,
        error=error,
        title=title,
        root_paper=root_paper,
        pdf_path=pdf_path,
    )


async def save_review_result(result: ReviewResult, *, pdf_path: Optional[str] = None) -> None:
    await db.save_review_result(result, pdf_path=pdf_path)


async def get_review(review_id: str) -> Optional[ReviewResult]:
    return await db.get_review(review_id)


async def delete_review(review_id: str) -> bool:
    return await db.delete_review(review_id)


async def list_reviews(limit: int = 50) -> list[dict[str, Any]]:
    return await db.list_reviews(limit=limit)


async def upsert_paper(paper: PaperMetadata) -> None:
    await db.upsert_paper(paper)


async def get_paper_by_doi(doi: str) -> Optional[PaperMetadata]:
    return await db.get_paper_by_doi(doi)
