"""Async arXiv API metadata and PDF connector with SHA-256 disk caching."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

import httpx

from app.config import settings
from app.domain.enums import SourceRole
from app.domain.schemas import PaperMetadata
from app.storage.database import normalize_doi
from app.storage.document_cache import DocumentCache, document_cache

ARXIV_API_URL = "https://export.arxiv.org/api/query"
ATOM_NS = "{http://www.w3.org/2005/Atom}"
ARXIV_NS = "{http://arxiv.org/schemas/atom}"

_ARXIV_ID_EXTRACT_RE = re.compile(
    r"(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?",
    re.IGNORECASE,
)


def normalize_arxiv_identifier(raw_id: str) -> str:
    """Normalize `arXiv:1706.03762`, URLs, or versioned IDs into canonical `1706.03762`."""
    cleaned = raw_id.strip()
    for prefix in (
        "https://arxiv.org/abs/",
        "http://arxiv.org/abs/",
        "https://arxiv.org/pdf/",
        "http://arxiv.org/pdf/",
        "https://doi.org/10.48550/arxiv.",
        "http://doi.org/10.48550/arxiv.",
        "10.48550/arxiv.",
        "arxiv:",
    ):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix) :]
            break

    cleaned = cleaned.removesuffix(".pdf").strip()
    match = _ARXIV_ID_EXTRACT_RE.search(cleaned)
    if match:
        return match.group(1)
    return re.sub(r"v\d+$", "", cleaned, flags=re.IGNORECASE)


def _collapse_ws(text: Optional[str]) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def _parse_atom_entry(xml_text: str, canonical_id: str) -> Optional[PaperMetadata]:
    """Parse the first Atom `<entry>` returned by the arXiv API into PaperMetadata."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None

    entry = root.find(f"{ATOM_NS}entry")
    if entry is None:
        return None

    title = _collapse_ws(entry.findtext(f"{ATOM_NS}title"))
    if not title or title.lower() == "error":
        return None

    authors = [
        _collapse_ws(author_el.findtext(f"{ATOM_NS}name"))
        for author_el in entry.findall(f"{ATOM_NS}author")
    ]
    authors = [a for a in authors if a]

    published = _collapse_ws(entry.findtext(f"{ATOM_NS}published"))
    year: Optional[int] = None
    if len(published) >= 4 and published[:4].isdigit():
        year = int(published[:4])

    abstract = _collapse_ws(entry.findtext(f"{ATOM_NS}summary")) or None
    doi = normalize_doi(_collapse_ws(entry.findtext(f"{ARXIV_NS}doi")))
    journal_ref = _collapse_ws(entry.findtext(f"{ARXIV_NS}journal_ref")) or "arXiv"

    pdf_url = f"https://arxiv.org/pdf/{canonical_id}.pdf"
    for link_el in entry.findall(f"{ATOM_NS}link"):
        if link_el.attrib.get("title") == "pdf" and link_el.attrib.get("href"):
            href = link_el.attrib["href"]
            pdf_url = href if href.endswith(".pdf") else f"{href}.pdf"
            break

    return PaperMetadata(
        paper_id=f"arxiv:{canonical_id}",
        title=title,
        authors=authors,
        year=year,
        doi=doi,
        arxiv_id=canonical_id,
        openalex_id=None,
        venue=journal_ref,
        pdf_url=pdf_url,
        abstract=abstract,
        is_retracted=False,
        source_role=SourceRole.PREPRINT,
    )


class ArxivConnector:
    """Async client for arXiv Atom metadata queries and cached PDF downloads."""

    NAMESPACE = "arxiv"

    def __init__(
        self,
        *,
        cache: Optional[DocumentCache] = None,
        timeout: float = 30.0,
    ) -> None:
        self.cache = cache or document_cache
        self.timeout = timeout

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": f"SciTrace/0.1 (mailto:{settings.openalex_mailto})",
        }

    async def get_metadata(self, arxiv_id: str) -> Optional[PaperMetadata]:
        """Fetch paper metadata from arXiv API and cache it under namespace `arxiv`."""
        canonical_id = normalize_arxiv_identifier(arxiv_id)
        if not canonical_id:
            return None

        cache_key = f"meta:{canonical_id}"
        cached = self.cache.get_json(self.NAMESPACE, cache_key)
        if isinstance(cached, dict):
            return PaperMetadata.model_validate(cached)

        try:
            async with httpx.AsyncClient(
                headers=self._headers,
                timeout=self.timeout,
                follow_redirects=True,
            ) as client:
                response = await client.get(ARXIV_API_URL, params={"id_list": canonical_id})
        except httpx.HTTPError:
            return None

        if response.status_code != 200:
            return None

        metadata = _parse_atom_entry(response.text, canonical_id)
        if metadata is None:
            return None

        self.cache.set_json(self.NAMESPACE, cache_key, metadata.model_dump(mode="json"))
        return metadata

    async def download_pdf(self, arxiv_id: str) -> Optional[Path]:
        """Download an arXiv PDF into DocumentCache and reuse it on subsequent calls."""
        canonical_id = normalize_arxiv_identifier(arxiv_id)
        if not canonical_id:
            return None

        cache_id = f"arxiv:{canonical_id}"
        existing = self.cache.get_pdf_path(cache_id)
        if existing is not None:
            return existing

        pdf_url = f"https://arxiv.org/pdf/{canonical_id}.pdf"
        try:
            async with httpx.AsyncClient(
                headers={**self._headers, "Accept": "application/pdf"},
                timeout=self.timeout,
                follow_redirects=True,
            ) as client:
                response = await client.get(pdf_url)
        except httpx.HTTPError:
            return None

        if response.status_code != 200:
            return None

        content = response.content
        if not content.startswith(b"%PDF") and b"%PDF" not in content[:1024]:
            return None

        return self.cache.save_pdf_bytes(cache_id, content)


arxiv_connector = ArxivConnector()
