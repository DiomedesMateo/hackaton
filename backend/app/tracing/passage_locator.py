"""Lightweight BM25 passage locator over parsed PDF blocks/tables or OpenAlex abstracts."""

from __future__ import annotations

import re
import unicodedata
from typing import Optional

from pydantic import BaseModel, Field
from rank_bm25 import BM25Okapi

from app.domain.schemas import BoundingBox, ExtractedClaim
from app.ingestion.pdf_parser import ParsedDocument

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[.\-%][a-z0-9]+)*")
_DISTINCTIVE_RE = re.compile(r"\b(?:[A-Z]{2,}[A-Za-z0-9\-]*|\d+(?:[.,]\d+)?%?)\b")
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "were",
        "have",
        "has",
        "are",
        "was",
        "been",
        "into",
        "than",
        "their",
        "which",
        "also",
        "such",
        "can",
        "may",
        "our",
        "not",
        "but",
        "all",
        "use",
        "using",
        "show",
        "shows",
        "los",
        "las",
        "una",
        "uno",
        "con",
        "por",
        "para",
        "que",
        "del",
        "como",
        "este",
        "esta",
        "son",
        "fue",
        "entre",
        "sobre",
    }
)


def _fold_ascii(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).lower()


def _tokenize(text: str) -> list[str]:
    """Accent-insensitive tokenizer preserving acronyms, Spanish terms, and numeric figures."""
    folded = _fold_ascii(text)
    tokens = [t for t in _TOKEN_RE.findall(folded) if len(t) >= 2]
    filtered = [t for t in tokens if t not in _STOPWORDS]
    return filtered or tokens


class LocatedPassage(BaseModel):
    """Best candidate evidence passage retrieved from a document or abstract."""

    text: str
    section: Optional[str] = None
    bbox: Optional[BoundingBox] = None
    score: float = 0.0
    from_abstract_only: bool = False
    candidates: list[str] = Field(default_factory=list)


def _infer_table_section(doc: ParsedDocument, table_page: int) -> str:
    """Infer a table's enclosing section from non-reference blocks on the same page."""
    page_secs = [
        blk.section
        for blk in doc.blocks
        if blk.bbox.page == table_page and blk.section not in {"Header", "References", "Acknowledgments"}
    ]
    if page_secs:
        for preferred in ("Results", "Methods", "Discussion", "Background", "Introduction", "Conclusion", "Body"):
            if preferred in page_secs:
                return preferred
        return page_secs[-1]
    return "Body"


class PassageLocator:
    """Retrieves top-k evidence passages via rank-bm25 without local embedding models."""

    def locate_in_document(
        self,
        doc: ParsedDocument,
        query: str,
        *,
        prefer_sections: Optional[set[str]] = None,
        exclude_sections: Optional[set[str]] = None,
        include_tables: bool = True,
        top_k: int = 5,
    ) -> Optional[LocatedPassage]:
        """Rank PDF blocks and tables with BM25Okapi and return the strongest evidence passage."""
        excluded = exclude_sections if exclude_sections is not None else {"References", "Acknowledgments"}
        preferred = prefer_sections or {"Results", "Discussion", "Abstract", "Methods"}

        entries: list[tuple[str, Optional[str], Optional[BoundingBox]]] = []
        for blk in doc.blocks:
            if blk.section in excluded:
                continue
            if len(blk.text.strip()) < 25:
                continue
            entries.append((blk.text.strip(), blk.section, blk.bbox))

        if include_tables:
            for tbl in doc.tables:
                if tbl.markdown.strip():
                    tbl_sec = _infer_table_section(doc, tbl.page)
                    entries.append((f"[Tabla página {tbl.page}]\n{tbl.markdown.strip()}", tbl_sec, tbl.bbox))

        if not entries:
            return None

        tokenized_corpus = [_tokenize(text) for text, _sec, _bbox in entries]
        query_tokens = _tokenize(query)
        if not query_tokens:
            text, section, bbox = entries[0]
            return LocatedPassage(
                text=text,
                section=section,
                bbox=bbox,
                score=0.0,
                from_abstract_only=False,
                candidates=[text],
            )

        bm25 = BM25Okapi(tokenized_corpus)
        raw_scores = bm25.get_scores(query_tokens)

        scored: list[tuple[float, int]] = []
        for idx, base_score in enumerate(raw_scores):
            score = float(base_score)
            section = entries[idx][1]
            if section in preferred:
                score *= 1.15
            scored.append((score, idx))

        scored.sort(key=lambda item: item[0], reverse=True)
        top_items = scored[: max(1, top_k)]

        best_score, best_idx = top_items[0]
        best_text, best_section, best_bbox = entries[best_idx]
        candidate_texts = [entries[idx][0] for _s, idx in top_items]

        return LocatedPassage(
            text=best_text,
            section=best_section,
            bbox=best_bbox,
            score=round(best_score, 4),
            from_abstract_only=False,
            candidates=candidate_texts,
        )

    def locate_internal_evidence(
        self,
        doc: ParsedDocument,
        claim: ExtractedClaim,
        *,
        top_k: int = 3,
    ) -> Optional[LocatedPassage]:
        """Retrieve top 2-3 diverse evidence passages across the full PDF for an OWN_FINDING.

        Strongly prioritizes Results/Experiments/Evaluation/Tables/Discussion over Background/Introduction,
        boosts distinctive technical keywords & metrics (e.g. MNIST, dropout, RBF, maxout, figures),
        and avoids echoing the exact same Abstract sentence back as evidence.
        """
        excluded = {"References", "Acknowledgments"}
        entries: list[tuple[str, Optional[str], Optional[BoundingBox], bool]] = []

        norm_claim_quote = _fold_ascii(" ".join(claim.source_span.quote.split()))
        claim_sec = (claim.source_span.section or "").strip().lower()

        claim_bbox = claim.source_span.bbox

        for blk in doc.blocks:
            if blk.section in excluded:
                continue
            cleaned = blk.text.strip()
            if len(cleaned) < 25:
                continue
            if blk.section == "Header" and blk.bbox.page == 1 and len(cleaned) < 250:
                continue
            norm_blk = _fold_ascii(" ".join(cleaned.split()))
            same_bbox = (
                claim_bbox is not None
                and blk.bbox.page == claim_bbox.page
                and blk.bbox.y0 - 2.0 <= claim_bbox.y0
                and claim_bbox.y1 <= blk.bbox.y1 + 2.0
                and blk.bbox.x0 - 4.0 <= claim_bbox.x0
                and claim_bbox.x1 <= blk.bbox.x1 + 4.0
            )
            if same_bbox or (
                len(norm_claim_quote) >= 20
                and (norm_claim_quote in norm_blk or norm_blk in norm_claim_quote)
            ):
                continue
            entries.append((cleaned, blk.section, blk.bbox, False))

        for tbl in doc.tables:
            if tbl.markdown.strip():
                tbl_sec = _infer_table_section(doc, tbl.page)
                entries.append(
                    (f"[Tabla página {tbl.page}]\n{tbl.markdown.strip()}", tbl_sec, tbl.bbox, True)
                )

        if not entries:
            return self.locate_in_document(doc, claim.text, include_tables=True, top_k=top_k)

        query_parts = [claim.text]
        if claim.metrics:
            for val in (
                claim.metrics.sample_size,
                claim.metrics.p_value,
                claim.metrics.effect_size,
                claim.metrics.confidence_interval,
                claim.metrics.population_or_dataset,
            ):
                if val:
                    query_parts.append(val)

        raw_query_blob = " ".join(query_parts)
        distinctive = _DISTINCTIVE_RE.findall(raw_query_blob)
        query_tokens = _tokenize(raw_query_blob) + _tokenize(" ".join(distinctive))

        if not query_tokens:
            return self.locate_in_document(doc, claim.text, include_tables=True, top_k=top_k)

        tokenized_corpus = [_tokenize(text) for text, _sec, _bbox, _is_tbl in entries]
        bm25 = BM25Okapi(tokenized_corpus)
        raw_scores = bm25.get_scores(query_tokens)

        distinctive_folded = {_fold_ascii(tok) for tok in distinctive if len(tok) >= 2}

        scored: list[tuple[float, int]] = []
        for idx, base_score in enumerate(raw_scores):
            score = float(base_score)
            text, section, _bbox, is_table = entries[idx]
            sec_lower = (section or "").lower()

            if is_table or sec_lower in {"results", "experiments", "evaluation"}:
                score *= 1.65
            elif sec_lower in {"methods", "discussion", "conclusion"}:
                score *= 1.25
            elif sec_lower in {"background", "introduction", "abstract", "header"}:
                score *= 0.65

            if distinctive_folded:
                entry_tokens = set(tokenized_corpus[idx])
                kw_hits = len(distinctive_folded & entry_tokens)
                if kw_hits > 0:
                    score += 0.45 * kw_hits

            scored.append((score, idx))

        scored.sort(key=lambda item: item[0], reverse=True)

        selected: list[tuple[float, str, Optional[str], Optional[BoundingBox]]] = []
        seen_norms: set[str] = set()
        for sc, idx in scored:
            text, section, bbox, _is_tbl = entries[idx]
            norm_key = _fold_ascii(" ".join(text.split()))[:160]
            if norm_key in seen_norms:
                continue
            if selected and sc <= 0.0:
                break
            seen_norms.add(norm_key)
            selected.append((sc, text, section, bbox))
            if len(selected) >= max(2, min(top_k, 3)):
                break

        if not selected:
            return self.locate_in_document(doc, claim.text, include_tables=True, top_k=top_k)

        best_score, _best_text, best_section, best_bbox = selected[0]
        formatted_passages: list[str] = []
        candidates: list[str] = []
        for _sc, text, section, bbox in selected:
            page_tag = f" · Pág. {bbox.page}" if bbox else ""
            sec_tag = section or "Cuerpo"
            formatted_passages.append(f"[{sec_tag}{page_tag}]\n{text}")
            candidates.append(text)

        return LocatedPassage(
            text="\n\n---\n\n".join(formatted_passages),
            section=best_section,
            bbox=best_bbox,
            score=round(best_score, 4),
            from_abstract_only=False,
            candidates=candidates,
        )

    def locate_in_abstract(
        self,
        abstract: Optional[str],
        query: str,
        *,
        top_k: int = 5,
    ) -> Optional[LocatedPassage]:
        """Fallback locator over OpenAlex/arXiv abstract text when full PDF is paywalled."""
        if not abstract or len(abstract.strip()) < 30:
            return None

        cleaned = abstract.strip()
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if len(s.strip()) >= 20]
        if len(sentences) <= 2:
            return LocatedPassage(
                text=cleaned,
                section="Abstract",
                bbox=None,
                score=1.0,
                from_abstract_only=True,
                candidates=[cleaned],
            )

        tokenized = [_tokenize(s) for s in sentences]
        query_tokens = _tokenize(query)
        if not query_tokens:
            return LocatedPassage(
                text=cleaned,
                section="Abstract",
                bbox=None,
                score=0.0,
                from_abstract_only=True,
                candidates=[cleaned],
            )

        bm25 = BM25Okapi(tokenized)
        scores = bm25.get_scores(query_tokens)
        ranked = sorted(enumerate(scores), key=lambda item: float(item[1]), reverse=True)
        top_ranked = ranked[: max(1, min(top_k, len(sentences)))]

        best_idx, best_score = top_ranked[0]
        window_parts = [sentences[best_idx]]
        if best_idx + 1 < len(sentences):
            window_parts.append(sentences[best_idx + 1])

        return LocatedPassage(
            text=" ".join(window_parts),
            section="Abstract",
            bbox=None,
            score=round(float(best_score), 4),
            from_abstract_only=True,
            candidates=[sentences[idx] for idx, _s in top_ranked],
        )


passage_locator = PassageLocator()
