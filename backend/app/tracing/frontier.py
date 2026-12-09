"""BFS frontier managing hop depth, cycle detection, deduplication, and per-claim node budgets."""

from __future__ import annotations

import re
from collections import deque
from typing import Optional

from pydantic import BaseModel, Field

from app.config import settings
from app.domain.schemas import (
    CircularCitationError,
    MaxDepthReachedError,
    PaperMetadata,
)
from app.storage.database import normalize_arxiv_id, normalize_doi

_TITLE_NORM_RE = re.compile(r"[^a-z0-9]+")


def normalize_title_key(title: Optional[str]) -> Optional[str]:
    """Normalize a paper title for fuzzy deduplication across connectors."""
    if not title:
        return None
    cleaned = _TITLE_NORM_RE.sub(" ", title.lower()).strip()
    if len(cleaned) < 8:
        return None
    return cleaned[:120]


def canonical_paper_keys(
    *,
    paper_id: Optional[str] = None,
    doi: Optional[str] = None,
    arxiv_id: Optional[str] = None,
    openalex_id: Optional[str] = None,
    title: Optional[str] = None,
) -> set[str]:
    """Compute canonical deduplication keys for a paper across DOI, arXiv, OpenAlex, and title."""
    keys: set[str] = set()
    if paper_id and paper_id.strip():
        keys.add(f"id:{paper_id.strip().lower()}")
    norm_doi = normalize_doi(doi)
    if norm_doi:
        keys.add(f"doi:{norm_doi}")
    norm_arxiv = normalize_arxiv_id(arxiv_id)
    if norm_arxiv:
        keys.add(f"arxiv:{norm_arxiv.lower()}")
    if openalex_id and openalex_id.strip():
        keys.add(f"oa:{openalex_id.strip().upper()}")
    norm_title = normalize_title_key(title)
    if norm_title:
        keys.add(f"title:{norm_title}")
    return keys


class FrontierItem(BaseModel):
    """Single queued citation hop waiting to be resolved and inspected."""

    paper_id: str
    hop: int = Field(..., ge=1)
    parent_paper_id: str
    citation_label: str
    claim_id: str
    metadata: Optional[PaperMetadata] = None
    raw_reference_text: Optional[str] = None
    doi: Optional[str] = None
    arxiv_id: Optional[str] = None
    title_guess: Optional[str] = None
    ancestry: list[str] = Field(default_factory=list)


class TraceFrontier:
    """Bounded BFS frontier enforcing hop limits, cycle detection, and per-claim node budget."""

    def __init__(
        self,
        *,
        max_hops: Optional[int] = None,
        max_nodes_per_claim: int = 6,
    ) -> None:
        self.max_hops = max_hops if max_hops is not None else settings.max_hops
        self.max_nodes_per_claim = max(1, max_nodes_per_claim)
        self._queue: deque[FrontierItem] = deque()
        self.visited_ids: set[str] = set()
        self._visited_keys: set[str] = set()
        self._enqueued_count: int = 0

    @property
    def enqueued_count(self) -> int:
        return self._enqueued_count

    @property
    def budget_exhausted(self) -> bool:
        return self._enqueued_count >= self.max_nodes_per_claim

    def mark_visited(
        self,
        *,
        paper_id: str,
        doi: Optional[str] = None,
        arxiv_id: Optional[str] = None,
        openalex_id: Optional[str] = None,
        title: Optional[str] = None,
    ) -> None:
        """Register a paper and all its canonical aliases as already visited."""
        self.visited_ids.add(paper_id)
        self._visited_keys.update(
            canonical_paper_keys(
                paper_id=paper_id,
                doi=doi,
                arxiv_id=arxiv_id,
                openalex_id=openalex_id,
                title=title,
            )
        )

    def mark_paper_visited(self, paper: PaperMetadata) -> None:
        """Convenience wrapper to mark a PaperMetadata instance as visited."""
        self.mark_visited(
            paper_id=paper.paper_id,
            doi=paper.doi,
            arxiv_id=paper.arxiv_id,
            openalex_id=paper.openalex_id,
            title=paper.title,
        )

    def is_visited(
        self,
        *,
        paper_id: Optional[str] = None,
        doi: Optional[str] = None,
        arxiv_id: Optional[str] = None,
        openalex_id: Optional[str] = None,
        title: Optional[str] = None,
    ) -> bool:
        """Return True if any canonical key of this paper has already been seen."""
        if paper_id and paper_id in self.visited_ids:
            return True
        keys = canonical_paper_keys(
            paper_id=paper_id,
            doi=doi,
            arxiv_id=arxiv_id,
            openalex_id=openalex_id,
            title=title,
        )
        return bool(keys & self._visited_keys)

    def push(self, item: FrontierItem) -> bool:
        """Enqueue a citation hop after validating hop limit, cycles, and node budget.

        Raises:
            MaxDepthReachedError: If `item.hop > self.max_hops`.
            CircularCitationError: If the target paper is already in `visited_ids`/aliases.

        Returns:
            True if enqueued, False if the per-claim node budget is exhausted.
        """
        if item.hop > self.max_hops:
            raise MaxDepthReachedError(
                f"Profundidad máxima ({self.max_hops}) alcanzada al intentar seguir '{item.citation_label}'.",
                depth=item.hop,
                max_hops=self.max_hops,
            )

        meta = item.metadata
        doi = meta.doi if meta else item.doi
        arxiv_id = meta.arxiv_id if meta else item.arxiv_id
        openalex_id = meta.openalex_id if meta else None
        title = meta.title if meta else item.title_guess

        if self.is_visited(
            paper_id=item.paper_id,
            doi=doi,
            arxiv_id=arxiv_id,
            openalex_id=openalex_id,
            title=title,
        ):
            cycle_path = [*item.ancestry, item.paper_id]
            raise CircularCitationError(
                f"Cita circular detectada hacia '{title or item.paper_id}'.",
                paper_id=item.paper_id,
                cycle_path=cycle_path,
            )

        if self.budget_exhausted:
            return False

        self.mark_visited(
            paper_id=item.paper_id,
            doi=doi,
            arxiv_id=arxiv_id,
            openalex_id=openalex_id,
            title=title,
        )
        self._queue.append(item)
        self._enqueued_count += 1
        return True

    def pop(self) -> Optional[FrontierItem]:
        """Pop the next FIFO item for breadth-first traversal."""
        if not self._queue:
            return None
        return self._queue.popleft()

    def __len__(self) -> int:
        return len(self._queue)

    def __bool__(self) -> bool:
        return bool(self._queue)
