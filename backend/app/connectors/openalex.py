"""Async OpenAlex API connector with polite-pool headers, disk caching, and OA PDF download."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

import httpx

from app.config import settings
from app.domain.enums import SourceRole
from app.domain.schemas import PaperMetadata
from app.storage.database import normalize_doi
from app.storage.document_cache import DocumentCache, document_cache

OPENALEX_BASE_URL = "https://api.openalex.org"
_OPENALEX_ID_RE = re.compile(r"(W\d+)$", re.IGNORECASE)
_ARXIV_IN_URL_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf)/|10\.48550/arxiv\.)(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})",
    re.IGNORECASE,
)


def _normalize_openalex_id(openalex_id: str) -> str:
    """Convert `https://openalex.org/W12345` or `w12345` into canonical `W12345`."""
    cleaned = openalex_id.strip()
    match = _OPENALEX_ID_RE.search(cleaned)
    return match.group(1).upper() if match else cleaned


def _reconstruct_abstract(inverted_index: Optional[dict[str, list[int]]]) -> Optional[str]:
    """Reconstruct plain-text abstract from OpenAlex `abstract_inverted_index`."""
    if not inverted_index or not isinstance(inverted_index, dict):
        return None

    positions: list[tuple[int, str]] = []
    for word, idxs in inverted_index.items():
        if not isinstance(idxs, list):
            continue
        for pos in idxs:
            if isinstance(pos, int):
                positions.append((pos, word))

    if not positions:
        return None

    positions.sort(key=lambda item: item[0])
    return " ".join(word for _pos, word in positions).strip() or None


def _extract_arxiv_from_work(work: dict[str, Any]) -> Optional[str]:
    """Best-effort arXiv ID extraction from OpenAlex DOI or OA location URLs."""
    candidates: list[str] = []
    if work.get("doi"):
        candidates.append(str(work["doi"]))
    for loc_key in ("best_oa_location", "primary_location"):
        loc = work.get(loc_key) or {}
        for url_key in ("landing_page_url", "pdf_url"):
            if loc.get(url_key):
                candidates.append(str(loc[url_key]))
    for loc in work.get("locations") or []:
        if not isinstance(loc, dict):
            continue
        for url_key in ("landing_page_url", "pdf_url"):
            if loc.get(url_key):
                candidates.append(str(loc[url_key]))

    for url in candidates:
        match = _ARXIV_IN_URL_RE.search(url)
        if match:
            return re.sub(r"v\d+$", "", match.group(1), flags=re.IGNORECASE)
    return None


def _extract_best_pdf_url(work: dict[str, Any]) -> Optional[str]:
    """Pick the most reliable open-access PDF URL exposed by an OpenAlex work record."""
    best_oa = work.get("best_oa_location") or {}
    if best_oa.get("pdf_url"):
        return str(best_oa["pdf_url"])

    primary_loc = work.get("primary_location") or {}
    if primary_loc.get("pdf_url"):
        return str(primary_loc["pdf_url"])

    for loc in work.get("locations") or []:
        if isinstance(loc, dict) and loc.get("pdf_url"):
            return str(loc["pdf_url"])

    oa = work.get("open_access") or {}
    if oa.get("oa_url"):
        return str(oa["oa_url"])
    return None


def _infer_source_role(work: dict[str, Any]) -> SourceRole:
    """Assign an initial SourceRole from OpenAlex work type when obvious."""
    work_type = str(work.get("type") or "").strip().lower()
    if work_type == "review":
        return SourceRole.SECONDARY_REVIEW
    if work_type == "preprint":
        return SourceRole.PREPRINT
    return SourceRole.UNKNOWN


def _work_to_metadata(work: dict[str, Any]) -> PaperMetadata:
    """Map an OpenAlex work JSON object to the SciTrace PaperMetadata contract."""
    raw_id = str(work.get("id") or "")
    openalex_id = _normalize_openalex_id(raw_id) if raw_id else None
    doi = normalize_doi(work.get("doi"))
    arxiv_id = _extract_arxiv_from_work(work)

    paper_id = openalex_id or (f"doi:{doi}" if doi else f"arxiv:{arxiv_id}" if arxiv_id else "unknown_paper")

    authors: list[str] = []
    for authorship in work.get("authorships") or []:
        author = (authorship or {}).get("author") or {}
        name = author.get("display_name")
        if name:
            authors.append(str(name))

    primary_loc = work.get("primary_location") or {}
    source_obj = primary_loc.get("source") or {}
    venue = source_obj.get("display_name")

    year_val = work.get("publication_year")
    year = int(year_val) if isinstance(year_val, int) else None

    return PaperMetadata(
        paper_id=paper_id,
        title=str(work.get("display_name") or work.get("title") or "Untitled"),
        authors=authors,
        year=year,
        doi=doi,
        arxiv_id=arxiv_id,
        openalex_id=openalex_id,
        venue=str(venue) if venue else None,
        pdf_url=_extract_best_pdf_url(work),
        abstract=_reconstruct_abstract(work.get("abstract_inverted_index")),
        is_retracted=bool(work.get("is_retracted", False)),
        source_role=_infer_source_role(work),
    )


class OpenAlexConnector:
    """Async client for OpenAlex metadata, references, retraction flags, and OA PDFs."""

    NAMESPACE = "openalex"

    def __init__(
        self,
        *,
        mailto: Optional[str] = None,
        cache: Optional[DocumentCache] = None,
        timeout: float = 25.0,
    ) -> None:
        self.mailto = mailto or settings.openalex_mailto
        self.cache = cache or document_cache
        self.timeout = timeout

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": f"SciTrace/0.1 (mailto:{self.mailto})",
            "Accept": "application/json",
        }

    async def _get_json(
        self,
        url: str,
        *,
        cache_key: str,
        params: Optional[dict[str, Any]] = None,
    ) -> Optional[dict[str, Any]]:
        """Fetch JSON from OpenAlex with transparent SHA-256 disk caching."""
        cached = self.cache.get_json(self.NAMESPACE, cache_key)
        if cached is not None:
            return cached

        query_params: dict[str, Any] = {"mailto": self.mailto}
        if params:
            query_params.update(params)

        try:
            async with httpx.AsyncClient(
                headers=self._headers,
                timeout=self.timeout,
                follow_redirects=True,
            ) as client:
                response = await client.get(url, params=query_params)
        except httpx.HTTPError:
            return None

        if response.status_code != 200:
            return None

        try:
            data = response.json()
        except ValueError:
            return None

        self.cache.set_json(self.NAMESPACE, cache_key, data)
        return data

    async def get_by_doi(self, doi: str) -> Optional[PaperMetadata]:
        """Resolve a paper's metadata from OpenAlex by DOI."""
        normalized = normalize_doi(doi)
        if not normalized:
            return None

        encoded_doi = quote(f"https://doi.org/{normalized}", safe=":/")
        url = f"{OPENALEX_BASE_URL}/works/{encoded_doi}"
        data = await self._get_json(url, cache_key=f"doi:{normalized}")
        if not data or not isinstance(data, dict):
            return None
        return _work_to_metadata(data)

    async def get_by_openalex_id(self, openalex_id: str) -> Optional[PaperMetadata]:
        """Resolve a paper's metadata from OpenAlex by OpenAlex Work ID (e.g. `W2741809807`)."""
        short_id = _normalize_openalex_id(openalex_id)
        if not short_id:
            return None

        url = f"{OPENALEX_BASE_URL}/works/{short_id}"
        data = await self._get_json(url, cache_key=f"work:{short_id}")
        if not data or not isinstance(data, dict):
            return None
        return _work_to_metadata(data)

    async def search_by_title(
        self,
        query: str,
        limit: int = 5,
        *,
        max_year: Optional[int] = None,
        exact_year: Optional[int] = None,
    ) -> list[PaperMetadata]:
        """Search OpenAlex works by title/query, optionally filtered by `exact_year` or `max_year`."""
        cleaned = re.sub(r"\s+", " ", query).strip()
        if len(cleaned) < 4:
            return []

        url = f"{OPENALEX_BASE_URL}/works"
        params: dict[str, Any] = {
            "search": cleaned,
            "per-page": max(1, min(limit, 25)),
        }
        cache_suffix = f":limit={limit}"
        if exact_year is not None:
            params["filter"] = f"publication_year:{exact_year}"
            cache_suffix += f":year={exact_year}"
        elif max_year is not None:
            params["filter"] = f"publication_year:<{max_year + 1}"
            cache_suffix += f":max_year_v2={max_year}"

        data = await self._get_json(
            url,
            cache_key=f"search:{cleaned.lower()}{cache_suffix}",
            params=params,
        )
        results = data.get("results") if (data and isinstance(data.get("results"), list)) else []
        if not results and exact_year is not None and max_year is not None:
            fallback_params = {
                "search": cleaned,
                "per-page": max(1, min(limit, 25)),
                "filter": f"publication_year:<{max_year + 1}",
            }
            data = await self._get_json(
                url,
                cache_key=f"search:{cleaned.lower()}:limit={limit}:max_year_v2={max_year}",
                params=fallback_params,
            )
            results = data.get("results") if (data and isinstance(data.get("results"), list)) else []

        return [_work_to_metadata(item) for item in results if isinstance(item, dict)]

    async def get_referenced_works(self, openalex_id: str, limit: int = 25) -> list[PaperMetadata]:
        """Fetch metadata for works cited by a given OpenAlex Work ID in a single batched query."""
        short_id = _normalize_openalex_id(openalex_id)
        if not short_id:
            return []

        work_data = await self._get_json(
            f"{OPENALEX_BASE_URL}/works/{short_id}",
            cache_key=f"work:{short_id}",
        )
        if not work_data:
            return []

        ref_urls = work_data.get("referenced_works") or []
        ref_ids = [_normalize_openalex_id(str(ref)) for ref in ref_urls[: max(1, limit)] if ref]
        if not ref_ids:
            return []

        filter_expr = "|".join(ref_ids)
        batch_data = await self._get_json(
            f"{OPENALEX_BASE_URL}/works",
            cache_key=f"refs:{short_id}:limit={limit}",
            params={"filter": f"openalex:{filter_expr}", "per-page": len(ref_ids)},
        )
        if not batch_data or not isinstance(batch_data.get("results"), list):
            return []
        return [_work_to_metadata(item) for item in batch_data["results"] if isinstance(item, dict)]

    async def download_oa_pdf(self, paper: PaperMetadata) -> Optional[Path]:
        """Download an open-access PDF into DocumentCache; returns None on paywalls or errors."""
        cache_id = paper.doi or paper.openalex_id or paper.arxiv_id or paper.paper_id
        existing = self.cache.get_pdf_path(cache_id)
        if existing is not None:
            return existing

        candidate_urls: list[str] = []
        if paper.pdf_url:
            candidate_urls.append(paper.pdf_url)

        work_data: Optional[dict[str, Any]] = None
        if paper.openalex_id:
            work_data = await self._get_json(
                f"{OPENALEX_BASE_URL}/works/{_normalize_openalex_id(paper.openalex_id)}",
                cache_key=f"work:{_normalize_openalex_id(paper.openalex_id)}",
            )
        elif paper.doi:
            norm_doi = normalize_doi(paper.doi)
            if norm_doi:
                encoded_doi = quote(f"https://doi.org/{norm_doi}", safe=":/")
                work_data = await self._get_json(
                    f"{OPENALEX_BASE_URL}/works/{encoded_doi}",
                    cache_key=f"doi:{norm_doi}",
                )

        if isinstance(work_data, dict):
            best_oa = work_data.get("best_oa_location") or {}
            if best_oa.get("pdf_url"):
                candidate_urls.append(str(best_oa["pdf_url"]))
            oa = work_data.get("open_access") or {}
            if oa.get("oa_url"):
                candidate_urls.append(str(oa["oa_url"]))
            for loc in work_data.get("locations") or []:
                if isinstance(loc, dict) and loc.get("pdf_url"):
                    candidate_urls.append(str(loc["pdf_url"]))

        if paper.arxiv_id:
            clean_arxiv = re.sub(r"v\d+$", "", paper.arxiv_id.strip(), flags=re.IGNORECASE)
            candidate_urls.append(f"https://arxiv.org/pdf/{clean_arxiv}.pdf")

        seen: set[str] = set()
        unique_urls: list[str] = []
        for url in candidate_urls:
            if url and url not in seen:
                seen.add(url)
                unique_urls.append(url)

        pdf_headers = {
            "User-Agent": f"SciTrace/0.1 (mailto:{self.mailto})",
            "Accept": "application/pdf,*/*;q=0.8",
        }

        pdf_timeout = min(self.timeout, 9.0)
        async with httpx.AsyncClient(
            headers=pdf_headers,
            timeout=pdf_timeout,
            follow_redirects=True,
        ) as client:
            for url in unique_urls:
                try:
                    response = await client.get(url)
                except httpx.HTTPError:
                    continue

                if response.status_code != 200:
                    continue

                content = response.content
                content_type = response.headers.get("content-type", "").lower()
                if content.startswith(b"%PDF") or ("application/pdf" in content_type and b"%PDF" in content[:1024]):
                    return self.cache.save_pdf_bytes(cache_id, content)

        return None


openalex_connector = OpenAlexConnector()
