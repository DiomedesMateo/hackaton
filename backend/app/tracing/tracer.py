"""Multi-hop recursive citation tracer orchestrating connectors, BM25 locator, and graph builder."""

from __future__ import annotations

import asyncio
import hashlib
import re
import unicodedata
from typing import Optional

from pydantic import BaseModel, Field

from app.config import settings
from app.connectors.arxiv import ArxivConnector, arxiv_connector
from app.connectors.openalex import OpenAlexConnector, openalex_connector
from app.domain.enums import ClaimType, NodeStatus, ReviewStatus, SourceRole
from app.domain.schemas import (
    BoundingBox,
    CircularCitationError,
    ExtractedClaim,
    MaxDepthReachedError,
    PaperMetadata,
    TraceEvent,
)
from app.ingestion.pdf_parser import PDFParser, ParsedDocument, ParsedReference, pdf_parser
from app.orchestration.event_bus import EventBus, event_bus
from app.storage.database import normalize_doi
from app.tracing.frontier import FrontierItem, TraceFrontier
from app.tracing.graph_builder import GraphBuilder
from app.tracing.passage_locator import LocatedPassage, PassageLocator, passage_locator
from app.tracing.source_classifier import SourceClassifier, source_classifier

_NUM_RE = re.compile(r"\d+")
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})([a-z])?\b", re.IGNORECASE)
_SURNAME_RE = re.compile(r"\b([A-ZÁÉÍÓÚÑÜ][a-zA-Záéíóúñü\-]{2,})\b")
_CONTENT_TOKEN_RE = re.compile(r"[a-z0-9]{4,}")
_YEAR_ONLY_LABEL_RE = re.compile(r"^[\(\[\s]*((?:19|20)\d{2}[a-z]?)[\)\]\s]*$", re.IGNORECASE)
_BRACKET_NUM_IN_TEXT_RE = re.compile(
    r"\[(\d{1,3}(?:\s*(?:[,;\-\u2013])\s*\d{1,3})*)\]"
)
_AUTHOR_NAME_PART = r"(?:(?:de\s+la|del|de|van|von)\s+)?[A-ZÁÉÍÓÚÑÜ][a-zA-Záéíóúñü\-]{2,}"
_COAUTHOR_PART = (
    rf"(?:\s+(?:et\s+al\.?|y\s+cols?\.?|y\s+colaboradores|"
    rf"(?:&|and|y)\s+{_AUTHOR_NAME_PART}))?"
)
_YEAR_SUFFIX_PART = r"(?:19\d{2}|20\d{2})[a-z]?"
_NARRATIVE_CITE_RE = re.compile(
    rf"\b({_AUTHOR_NAME_PART}{_COAUTHOR_PART})\s*\(\s*({_YEAR_SUFFIX_PART}(?:\s*[,;]\s*{_YEAR_SUFFIX_PART})*)\s*\)",
    re.UNICODE,
)
_PAREN_CITE_RE = re.compile(
    rf"\(([^()]*?{_AUTHOR_NAME_PART}{_COAUTHOR_PART}\s*,?\s+{_YEAR_SUFFIX_PART}[^()]*?)\)",
    re.UNICODE,
)
_PAREN_ITEM_RE = re.compile(
    rf"({_AUTHOR_NAME_PART}{_COAUTHOR_PART})\s*,?\s+({_YEAR_SUFFIX_PART})\b",
    re.UNICODE,
)
_NON_AUTHOR_WORDS = frozenset(
    {
        "et",
        "al",
        "cols",
        "col",
        "fig",
        "figure",
        "figura",
        "table",
        "tabla",
        "sec",
        "section",
        "seccion",
        "ref",
        "see",
        "ver",
        "and",
        "the",
        "van",
        "von",
        "del",
        "los",
        "las",
        "in",
        "en",
        "since",
        "desde",
        "during",
        "durante",
        "between",
        "entre",
        "from",
        "after",
        "before",
        "until",
        "hasta",
        "year",
        "ano",
        "work",
        "works",
        "study",
        "studies",
        "results",
        "methods",
        "model",
        "models",
        "paper",
        "prior",
        "recent",
        "previous",
    }
)
_GENERIC_ACADEMIC_STOPWORDS = frozenset(
    {
        "with",
        "from",
        "that",
        "this",
        "their",
        "which",
        "also",
        "such",
        "using",
        "used",
        "based",
        "study",
        "paper",
        "model",
        "models",
        "method",
        "methods",
        "results",
        "analysis",
        "review",
        "approach",
        "journal",
        "proceedings",
        "conference",
        "international",
        "press",
        "university",
        "article",
        "para",
        "como",
        "sobre",
        "entre",
        "este",
        "esta",
        "estos",
        "estas",
        "estudio",
        "analisis",
        "resultados",
        "modelo",
        "modelos",
        "metodo",
        "metodos",
        "articulo",
        "revista",
        "patient",
        "patients",
        "paciente",
        "pacientes",
        "clinical",
        "clinico",
        "clinica",
        "clinicos",
        "clinicas",
        "treatment",
        "tratamiento",
        "therapy",
        "terapia",
        "cases",
        "casos",
        "group",
        "grupo",
    }
)

_DOMAIN_CLUSTERS: dict[str, frozenset[str]] = {
    "covid_virology": frozenset(
        {
            "covid",
            "covid19",
            "sars",
            "cov2",
            "coronavirus",
            "pandemic",
            "pandemia",
            "wuhan",
            "pneumonia",
            "neumonia",
            "respiratory",
            "respiratorio",
            "lockdown",
            "confinamiento",
        }
    ),
    "oncology": frozenset(
        {
            "cancer",
            "oncology",
            "oncologia",
            "tumor",
            "tumoral",
            "tumors",
            "tumores",
            "carcinoma",
            "melanoma",
            "leukemia",
            "leucemia",
            "metastasis",
            "metastatic",
            "metastasico",
            "chemotherapy",
            "quimioterapia",
            "immunotherapy",
            "inmunoterapia",
            "breast",
            "mama",
            "neoplasm",
            "neoplasia",
        }
    ),
    "supply_chain": frozenset(
        {
            "supply",
            "chain",
            "cadena",
            "suministro",
            "logistics",
            "logistica",
            "inventory",
            "inventario",
            "manufacturing",
            "manufactura",
            "procurement",
        }
    ),
    "astrophysics": frozenset(
        {
            "galaxy",
            "galaxia",
            "exoplanet",
            "exoplaneta",
            "supernova",
            "quasar",
            "cosmology",
            "cosmologia",
            "astrophysics",
            "astrofisica",
        }
    ),
}

_DISJOINT_DOMAIN_PAIRS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"covid_virology", "oncology"}),
        frozenset({"covid_virology", "astrophysics"}),
        frozenset({"oncology", "supply_chain"}),
        frozenset({"oncology", "astrophysics"}),
        frozenset({"supply_chain", "astrophysics"}),
    }
)


def _detect_domain_clusters(text: str) -> set[str]:
    folded = _fold_ascii(text)
    raw_tokens = set(re.findall(r"[a-z0-9]{3,}", folded))
    if "covid-19" in folded or "covid 19" in folded:
        raw_tokens.add("covid19")
    if "sars-cov-2" in folded or "sars-cov" in folded:
        raw_tokens.add("sars")
        raw_tokens.add("cov2")
    matched: set[str] = set()
    for cluster_name, keywords in _DOMAIN_CLUSTERS.items():
        if raw_tokens & keywords:
            matched.add(cluster_name)
    return matched


def _has_disjoint_domain(claim_text: str, candidate_text: str) -> Optional[str]:
    """Return reason string if claim and candidate belong to clearly disjoint scientific domains."""
    claim_domains = _detect_domain_clusters(claim_text)
    cand_domains = _detect_domain_clusters(candidate_text)
    if not claim_domains or not cand_domains:
        return None
    if claim_domains & cand_domains:
        return None
    for c_dom in claim_domains:
        for k_dom in cand_domains:
            if frozenset({c_dom, k_dom}) in _DISJOINT_DOMAIN_PAIRS:
                return f"dominio disjunto detectado ({c_dom} vs. {k_dom})"
    return None


def _fold_ascii(text: str) -> str:
    """Lowercase and strip accents/diacritics for accent-insensitive Spanish/English matching."""
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).lower()


def _strip_outer_delimiters(label: str) -> str:
    """Strip outer parentheses or non-numeric brackets from citation labels like `(Ivanov & Dolgui, 2021)`."""
    cleaned = label.strip()
    while len(cleaned) >= 2 and cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = cleaned[1:-1].strip()
    if (
        len(cleaned) >= 2
        and cleaned.startswith("[")
        and cleaned.endswith("]")
        and not cleaned[1:-1].strip().isdigit()
    ):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def _extract_expected_surnames(label: str, ref: Optional[ParsedReference]) -> list[str]:
    """Extract candidate author surnames from an inline citation label or bibliography entry."""
    surnames: list[str] = []
    cleaned_label = _strip_outer_delimiters(label)

    for match in _SURNAME_RE.findall(cleaned_label):
        folded = _fold_ascii(match)
        if folded not in _NON_AUTHOR_WORDS and folded not in surnames:
            surnames.append(folded)

    if surnames:
        return surnames[:2]

    if ref and ref.raw_text:
        head = re.sub(r"^(?:\[\d+\]|\d+\.)\s*", "", ref.raw_text.strip())
        year_m = _YEAR_RE.search(head)
        author_segment = head[: year_m.start()] if year_m and year_m.start() > 3 else head.split(".")[0]
        for match in _SURNAME_RE.findall(author_segment[:120]):
            folded = _fold_ascii(match)
            if len(folded) >= 3 and folded not in _NON_AUTHOR_WORDS and folded not in surnames:
                surnames.append(folded)
                if len(surnames) >= 2:
                    break

    return surnames


def _extract_cited_year(label: str, ref: Optional[ParsedReference]) -> Optional[int]:
    """Extract the explicit publication year cited in the inline label or bibliography entry."""
    m = _YEAR_RE.search(label)
    if m:
        return int(m.group(1))
    if ref and ref.raw_text:
        m = _YEAR_RE.search(ref.raw_text)
        if m:
            return int(m.group(1))
    return None


def _domain_tokens(text: str) -> set[str]:
    folded = _fold_ascii(text)
    return {
        tok
        for tok in _CONTENT_TOKEN_RE.findall(folded)
        if tok not in _GENERIC_ACADEMIC_STOPWORDS and not tok.isdigit()
    }


def validate_citation_candidate(
    candidate: PaperMetadata,
    *,
    citing_year: Optional[int],
    label: str,
    ref: Optional[ParsedReference],
    claim_text: str,
    resolved_by_exact_id: bool = False,
    is_top_search_result: bool = False,
) -> tuple[bool, str]:
    """Validate that an external candidate paper plausibly matches the cited reference.

    Supports cross-lingual manuscripts (e.g. Spanish claim citing English papers):
      (a) Temporal plausibility: ALWAYS enforce `candidate.year <= citing_year + 1` (and cited-year proximity).
      (b) Exact DOI or matched bibliography title overlap (>= 0.35 in the original language of the reference).
      (c) When no bibliography entry exists, accept author(s) + exact cited year on filtered OpenAlex hits.
    """
    if citing_year is not None and candidate.year is not None:
        if candidate.year > citing_year + 1:
            return (
                False,
                f"año del candidato ({candidate.year}) posterior al artículo citante ({citing_year})",
            )

    cited_year = _extract_cited_year(label, ref)
    if cited_year is not None and candidate.year is not None and not resolved_by_exact_id:
        if abs(candidate.year - cited_year) > 2:
            return (
                False,
                f"año del candidato ({candidate.year}) no coincide con la cita ({cited_year})",
            )

    if resolved_by_exact_id:
        return True, "ok_exact_id"
    if ref and ref.doi and candidate.doi and normalize_doi(ref.doi) == normalize_doi(candidate.doi):
        return True, "ok_same_doi"

    expected_surnames = _extract_expected_surnames(label, ref)
    first_author_match = False
    both_authors_match = False
    any_author_match = False

    if expected_surnames and candidate.authors:
        folded_authors = [_fold_ascii(a) for a in candidate.authors]
        first_author_tokens = set(re.findall(r"[a-z]{3,}", folded_authors[0]))
        all_author_tokens = set(re.findall(r"[a-z]{3,}", " ".join(folded_authors)))

        primary_surname = expected_surnames[0]
        first_author_match = primary_surname in first_author_tokens or primary_surname in all_author_tokens
        if len(expected_surnames) >= 2:
            both_authors_match = all(s in all_author_tokens for s in expected_surnames[:2])
        any_author_match = first_author_match or any(s in all_author_tokens for s in expected_surnames)

    cand_title_tokens = _domain_tokens(candidate.title)
    cand_all_tokens = _domain_tokens(f"{candidate.title} {candidate.abstract or ''}")

    if ref is not None:
        bib_source = ref.title_guess or ref.raw_text
        bib_tokens = _domain_tokens(bib_source)
        bib_title_overlap = len(cand_title_tokens & bib_tokens)
        bib_denom = max(min(len(cand_title_tokens), len(bib_tokens)), 1)
        bib_overlap_ratio = bib_title_overlap / bib_denom
        bib_all_overlap = len(cand_all_tokens & bib_tokens)

        if bib_title_overlap >= 2 and bib_overlap_ratio >= 0.35:
            return True, "ok_bibliography_title"

        claim_tokens = _domain_tokens(claim_text)
        combined_overlap = len(cand_all_tokens & (bib_tokens | claim_tokens))
        if expected_surnames and candidate.authors:
            if any_author_match and (bib_all_overlap >= 1 or combined_overlap >= 1):
                return True, "ok_author_and_bib_lexical"
            if both_authors_match and cited_year is not None and candidate.year == cited_year and not ref.title_guess:
                return True, "ok_coauthors_exact_year"
            return (
                False,
                "candidato no coincide suficientemente con el título/autor de la entrada bibliográfica",
            )

        if bib_all_overlap >= 3:
            return True, "ok_bib_lexical_overlap"
        return False, "solapamiento léxico insuficiente con la entrada bibliográfica"

    disjoint_reason = _has_disjoint_domain(
        claim_text,
        f"{candidate.title} {candidate.abstract or ''}",
    )
    if disjoint_reason is not None:
        return False, disjoint_reason

    claim_tokens = _domain_tokens(claim_text)
    claim_overlap = len(cand_all_tokens & claim_tokens)
    exact_year_match = cited_year is not None and candidate.year == cited_year

    if expected_surnames and candidate.authors:
        if both_authors_match and exact_year_match:
            return True, "ok_coauthors_and_exact_year"

        if first_author_match and exact_year_match and (is_top_search_result or claim_overlap >= 1):
            return True, "ok_first_author_and_exact_year"

        if any_author_match and claim_overlap >= 1:
            return True, "ok_author_and_claim_lexical"

        return (
            False,
            f"sin coincidencia suficiente de autor/año exacto ({expected_surnames[0]}, {cited_year})",
        )

    title_claim_overlap = len(cand_title_tokens & claim_tokens)
    title_ratio = title_claim_overlap / max(len(cand_title_tokens), 1)
    if (title_claim_overlap >= 2 and title_ratio >= 0.35) or claim_overlap >= 3:
        return True, "ok_lexical_overlap"

    return False, "solapamiento léxico insuficiente con la afirmación/referencia"


def _expand_numeric_group(inner: str) -> list[str]:
    """Expand numeric citation lists/ranges (`3, 4`, `3-5`) into individual bracketed numbers."""
    out: list[str] = []
    for part in re.split(r"[,;]", inner):
        token = part.strip()
        if not token:
            continue
        range_m = re.match(r"^(\d{1,3})\s*[\-\u2013]\s*(\d{1,3})$", token)
        if range_m:
            start_n, end_n = int(range_m.group(1)), int(range_m.group(2))
            if start_n <= end_n and (end_n - start_n) <= 5:
                for n in range(start_n, end_n + 1):
                    out.append(f"[{n}]")
                continue
        if token.isdigit() and len(token) <= 3:
            out.append(f"[{token}]")
        else:
            return []
    return out


def _expand_citation_labels(labels: list[str]) -> list[str]:
    """Split combined inline markers (`[3, 4]`, `[3-5]`, `(A, 2020; B, 2021)`) into individual labels."""
    expanded: list[str] = []
    seen: set[str] = set()

    for raw in labels:
        cleaned = raw.strip()
        if not cleaned:
            continue

        unwrapped_num = (
            cleaned[1:-1].strip()
            if (
                (cleaned.startswith("[") and cleaned.endswith("]"))
                or (cleaned.startswith("(") and cleaned.endswith(")"))
            )
            else cleaned
        )
        if re.match(r"^\d{1,3}(?:\s*[,;\-\u2013]\s*\d{1,3})+$", unwrapped_num):
            numeric_items = _expand_numeric_group(unwrapped_num)
            if numeric_items:
                for lbl in numeric_items:
                    if lbl not in seen:
                        seen.add(lbl)
                        expanded.append(lbl)
                continue

        if cleaned.isdigit() and len(cleaned) <= 3:
            lbl = f"[{cleaned}]"
            if lbl not in seen:
                seen.add(lbl)
                expanded.append(lbl)
            continue

        if cleaned.startswith("(") and cleaned.endswith(")") and ";" in cleaned:
            inner = cleaned[1:-1]
            for part in inner.split(";"):
                token = part.strip()
                if token and token not in seen:
                    seen.add(token)
                    expanded.append(token)
            continue

        if cleaned not in seen:
            seen.add(cleaned)
            expanded.append(cleaned)

    return expanded


def _extract_author_year_citations_from_text(text: str) -> list[str]:
    """Extract narrative (`Szegedy et al. (2014b)`, `Muciño y cols. (2020)`) and parenthetical citations."""
    found: list[str] = []
    seen: set[str] = set()

    def _add_if_valid(author_part: str, year_token: str) -> None:
        words = _SURNAME_RE.findall(author_part)
        if not words:
            return
        first_word_folded = _fold_ascii(words[0])
        if first_word_folded in _NON_AUTHOR_WORDS:
            return
        candidate = f"{author_part.strip()} ({year_token.strip()})"
        key = _fold_ascii(candidate)
        if key not in seen:
            seen.add(key)
            found.append(candidate)

    for match in _NARRATIVE_CITE_RE.finditer(text):
        author_part = match.group(1).strip()
        years_raw = match.group(2)
        for yr in re.split(r"[,;]", years_raw):
            yr_clean = yr.strip()
            if yr_clean:
                _add_if_valid(author_part, yr_clean)

    for paren_match in _PAREN_CITE_RE.finditer(text):
        inner = paren_match.group(1)
        for item in _PAREN_ITEM_RE.finditer(inner):
            _add_if_valid(item.group(1).strip(), item.group(2).strip())

    return found


def _recover_citation_labels(claim: ExtractedClaim, expanded_labels: list[str]) -> list[str]:
    """Enrich year-only labels like `(2014b)` or empty labels on CITED_CLAIM from claim quote/text."""
    recovered_from_quote = _extract_author_year_citations_from_text(claim.source_span.quote)
    if not recovered_from_quote:
        recovered_from_quote = _extract_author_year_citations_from_text(claim.text)

    bracket_from_quote: list[str] = []
    for bm in _BRACKET_NUM_IN_TEXT_RE.finditer(claim.source_span.quote):
        bracket_from_quote.extend(_expand_citation_labels([f"[{bm.group(1)}]"]))

    result: list[str] = []
    seen: set[str] = set()

    def _push(lbl: str) -> None:
        key = _fold_ascii(lbl.strip())
        if key and key not in seen:
            seen.add(key)
            result.append(lbl.strip())

    for lbl in expanded_labels:
        ym = _YEAR_ONLY_LABEL_RE.match(lbl.strip())
        if ym:
            year_token = ym.group(1).lower()
            year_digits = year_token[:4]
            matched_narrative = [
                c
                for c in recovered_from_quote
                if year_token in _fold_ascii(c) or year_digits in _fold_ascii(c)
            ]
            if matched_narrative:
                for mc in matched_narrative:
                    _push(mc)
                continue
        _push(lbl)

    if not result:
        for mc in recovered_from_quote:
            _push(mc)
    if not result:
        for bm_lbl in bracket_from_quote:
            _push(bm_lbl)

    return result


def _match_reference_by_keywords(
    claim: ExtractedClaim,
    references: list[ParsedReference],
) -> Optional[ParsedReference]:
    """Match an uncited CITED_CLAIM against PDF bibliography ONLY when strong lexical overlap exists."""
    if not references:
        return None
    claim_tokens = _domain_tokens(f"{claim.text} {claim.source_span.quote}")
    if len(claim_tokens) < 2:
        return None

    best_ref: Optional[ParsedReference] = None
    best_overlap = 0
    for ref in references:
        ref_tokens = _domain_tokens(ref.title_guess or ref.raw_text)
        overlap = len(claim_tokens & ref_tokens)
        if overlap > best_overlap:
            best_overlap = overlap
            best_ref = ref

    return best_ref if best_overlap >= 2 else None


def _match_reference(label: str, references: list[ParsedReference]) -> Optional[ParsedReference]:
    """Match an inline citation label (`[12]`, `(Ivanov & Dolgui, 2021)`, `Muciño y cols. (2020)`) to a ParsedReference."""
    if not references or not label.strip():
        return None

    clean_label = _strip_outer_delimiters(label)
    label_folded = _fold_ascii(clean_label)

    for ref in references:
        if _fold_ascii(_strip_outer_delimiters(ref.label)) == label_folded:
            return ref

    if re.match(r"^\[?\d{1,3}[\]\.\)]?$", clean_label):
        target_num = _NUM_RE.findall(clean_label)[0]
        for ref in references:
            ref_m = re.match(r"^\[?(\d{1,4})[\]\.\)]?$", ref.label.strip())
            if ref_m and ref_m.group(1) == target_num:
                return ref

    year_match = _YEAR_RE.search(clean_label)
    surnames = [
        _fold_ascii(s)
        for s in _SURNAME_RE.findall(clean_label)
        if _fold_ascii(s) not in _NON_AUTHOR_WORDS
    ]
    if surnames:
        primary_surname = surnames[0]
        target_year_digits = year_match.group(1) if year_match else None
        target_year_full = (
            f"{year_match.group(1)}{(year_match.group(2) or '').lower()}" if year_match else None
        )

        if len(surnames) >= 2:
            second_surname = surnames[1]
            for ref in references:
                raw_folded = _fold_ascii(ref.raw_text)
                if (
                    primary_surname in raw_folded
                    and second_surname in raw_folded
                    and (target_year_digits is None or target_year_digits in raw_folded)
                ):
                    return ref

        if target_year_full and target_year_full != target_year_digits:
            for ref in references:
                raw_folded = _fold_ascii(ref.raw_text)
                if primary_surname in raw_folded and target_year_full in raw_folded:
                    return ref

        for ref in references:
            raw_folded = _fold_ascii(ref.raw_text)
            if primary_surname in raw_folded and (
                target_year_digits is None or target_year_digits in raw_folded
            ):
                return ref

    return None


def _make_stub_paper_id(seed: str) -> str:
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
    return f"unresolved_{digest}"


class TraceHop(BaseModel):
    """Single resolved or blocked hop within a claim's provenance chain."""

    hop: int = Field(..., ge=0)
    paper: PaperMetadata
    status: NodeStatus
    source_role: SourceRole = SourceRole.UNKNOWN
    passage_text: Optional[str] = None
    passage_section: Optional[str] = None
    passage_bbox: Optional[BoundingBox] = None
    from_abstract_only: bool = False
    statement_in_paper: Optional[str] = None
    citation_label: str = ""
    next_cited_labels: list[str] = Field(default_factory=list)
    note: Optional[str] = None


class ClaimTrace(BaseModel):
    """Ordered provenance trace produced for a single ExtractedClaim."""

    claim_id: str
    hops: list[TraceHop] = Field(default_factory=list)
    primary_hop: Optional[TraceHop] = None
    has_retracted_source: bool = False
    has_paywall_block: bool = False
    has_circular_citation: bool = False
    max_depth_reached: bool = False
    warnings: list[str] = Field(default_factory=list)


class CitationTracer:
    """BFS multi-hop tracer resolving cited claims back to primary empirical evidence."""

    def __init__(
        self,
        *,
        openalex: Optional[OpenAlexConnector] = None,
        arxiv: Optional[ArxivConnector] = None,
        parser: Optional[PDFParser] = None,
        classifier: Optional[SourceClassifier] = None,
        locator: Optional[PassageLocator] = None,
        bus: Optional[EventBus] = None,
        max_hops: Optional[int] = None,
        max_nodes_per_claim: int = 6,
    ) -> None:
        self.openalex = openalex or openalex_connector
        self.arxiv = arxiv or arxiv_connector
        self.parser = parser or pdf_parser
        self.classifier = classifier or source_classifier
        self.locator = locator or passage_locator
        self.bus = bus or event_bus
        self.max_hops = max_hops if max_hops is not None else settings.max_hops
        self.max_nodes_per_claim = max_nodes_per_claim

    async def _emit(
        self,
        review_id: Optional[str],
        message: str,
        progress: int,
        payload: Optional[dict] = None,
    ) -> None:
        if not review_id:
            return
        await self.bus.publish(
            TraceEvent(
                review_id=review_id,
                stage=ReviewStatus.TRACING,
                message=message,
                progress=progress,
                payload=payload or {},
            )
        )

    async def _resolve_reference_metadata(
        self,
        label: str,
        ref: Optional[ParsedReference],
        *,
        citing_year: Optional[int],
        claim_text: str,
        known_ancestor_ids: Optional[set[str]] = None,
    ) -> Optional[PaperMetadata]:
        """Resolve and strictly validate a bibliography reference via OpenAlex/arXiv."""
        ancestors = known_ancestor_ids or set()
        max_year = (citing_year + 1) if citing_year is not None else None

        if ref is not None and ref.doi:
            meta = await self.openalex.get_by_doi(ref.doi)
            if meta is not None:
                if meta.paper_id in ancestors:
                    return meta
                ok, _reason = validate_citation_candidate(
                    meta,
                    citing_year=citing_year,
                    label=label,
                    ref=ref,
                    claim_text=claim_text,
                    resolved_by_exact_id=True,
                )
                if ok:
                    return meta

        if ref is not None and ref.arxiv_id:
            arxiv_meta = await self.arxiv.get_metadata(ref.arxiv_id)
            if arxiv_meta is not None:
                if arxiv_meta.doi:
                    oa_meta = await self.openalex.get_by_doi(arxiv_meta.doi)
                    if oa_meta is not None:
                        arxiv_meta.is_retracted = oa_meta.is_retracted
                        arxiv_meta.openalex_id = oa_meta.openalex_id
                if arxiv_meta.paper_id in ancestors:
                    return arxiv_meta
                ok, _reason = validate_citation_candidate(
                    arxiv_meta,
                    citing_year=citing_year,
                    label=label,
                    ref=ref,
                    claim_text=claim_text,
                    resolved_by_exact_id=True,
                )
                if ok:
                    return arxiv_meta

        cleaned_label = _strip_outer_delimiters(label)
        cited_year = _extract_cited_year(cleaned_label, ref)
        if ref is not None:
            query = (ref.title_guess or ref.raw_text[:180]).strip()
        else:
            query = cleaned_label if len(cleaned_label) >= 6 and not cleaned_label.isdigit() else ""

        if not query:
            return None

        use_exact_year = cited_year if (ref is None or not ref.title_guess) else None
        if use_exact_year is not None and max_year is not None and use_exact_year > max_year:
            use_exact_year = None

        try:
            hits = await self.openalex.search_by_title(
                query,
                limit=5,
                max_year=max_year,
                exact_year=use_exact_year,
            )
        except TypeError:
            try:
                hits = await self.openalex.search_by_title(query, limit=5, max_year=max_year)
            except TypeError:
                hits = await self.openalex.search_by_title(query, limit=5)

        for idx, candidate in enumerate(hits):
            ok, _reason = validate_citation_candidate(
                candidate,
                citing_year=citing_year,
                label=cleaned_label,
                ref=ref,
                claim_text=claim_text,
                resolved_by_exact_id=False,
                is_top_search_result=(idx == 0),
            )
            if ok:
                return candidate

        return None

    async def _fetch_and_parse_paper(self, paper: PaperMetadata) -> Optional[ParsedDocument]:
        """Attempt open-access PDF download and PyMuPDF parsing; returns None on paywall/error."""
        pdf_path = None
        if paper.arxiv_id:
            pdf_path = await self.arxiv.download_pdf(paper.arxiv_id)
        if pdf_path is None:
            pdf_path = await self.openalex.download_oa_pdf(paper)
        if pdf_path is None:
            return None

        try:
            return await asyncio.to_thread(self.parser.parse, pdf_path)
        except Exception:
            return None

    async def trace_claim(
        self,
        *,
        claim: ExtractedClaim,
        root_paper: PaperMetadata,
        root_doc: ParsedDocument,
        graph_builder: GraphBuilder,
        review_id: Optional[str] = None,
        progress: int = 55,
        language: str = "en",
    ) -> ClaimTrace:
        """Trace a single claim either internally (`OWN_FINDING`) or across citation hops."""
        is_en = not (language or "en").strip().lower().startswith("es")
        trace = ClaimTrace(claim_id=claim.claim_id)

        graph_builder.add_node(
            root_paper,
            hop=0,
            status=NodeStatus.RESOLVED,
            claim_id=claim.claim_id,
            snippet=claim.source_span.quote,
        )

        expanded_labels = _expand_citation_labels(claim.cited_ref_labels)
        if claim.claim_type == ClaimType.CITED_CLAIM:
            expanded_labels = _recover_citation_labels(claim, expanded_labels)
            if not expanded_labels:
                kw_ref = _match_reference_by_keywords(claim, root_doc.references)
                if kw_ref is not None:
                    expanded_labels = [kw_ref.label]

        if claim.claim_type == ClaimType.CITED_CLAIM and not expanded_labels:
            trace.warnings.append(
                "No external source resolved to verify citation"
                if is_en
                else "Sin fuente externa resuelta para verificar la cita"
            )
            await self._emit(
                review_id,
                (
                    f"[{claim.claim_id}] Cited claim without resolvable bibliography label."
                    if is_en
                    else f"[{claim.claim_id}] Afirmación citada sin etiqueta bibliográfica resoluble."
                ),
                progress,
                {"claim_id": claim.claim_id, "hop": 0},
            )
            return trace

        if claim.claim_type == ClaimType.OWN_FINDING or not expanded_labels:
            located = self.locator.locate_internal_evidence(
                root_doc,
                claim,
                top_k=3,
            )
            internal_label = "Internal evidence" if is_en else "Evidencia interna"
            internal_hop = TraceHop(
                hop=0,
                paper=root_paper,
                status=NodeStatus.RESOLVED,
                source_role=SourceRole.PRIMARY_EMPIRICAL,
                passage_text=located.text if located else claim.source_span.quote,
                passage_section=located.section if located else claim.source_span.section,
                passage_bbox=located.bbox if located else claim.source_span.bbox,
                from_abstract_only=False,
                statement_in_paper=claim.source_span.quote,
                citation_label=internal_label,
                note=(
                    "Own finding contrasted against the 2-3 most relevant Results/Experiments/Tables/Discussion passages in the same PDF."
                    if is_en
                    else "Hallazgo propio contrastado contra los 2-3 fragmentos más relevantes de Results/Experiments/Tablas/Discussion del mismo PDF."
                ),
            )
            trace.hops.append(internal_hop)
            trace.primary_hop = internal_hop
            graph_builder.add_edge(
                root_paper.paper_id,
                root_paper.paper_id,
                claim_id=claim.claim_id,
                citation_label=internal_label,
                relation="cites",
                label=internal_label,
            )
            await self._emit(
                review_id,
                (
                    f"[{claim.claim_id}] Internal evidence located in audited manuscript."
                    if is_en
                    else f"[{claim.claim_id}] Evidencia interna localizada en el artículo base."
                ),
                progress,
                {"claim_id": claim.claim_id, "hop": 0},
            )
            return trace

        frontier = TraceFrontier(
            max_hops=self.max_hops,
            max_nodes_per_claim=self.max_nodes_per_claim,
        )
        frontier.mark_paper_visited(root_paper)

        await self._enqueue_labels(
            labels=expanded_labels[:3],
            parent_paper=root_paper,
            parent_doc=root_doc,
            next_hop=1,
            ancestry=[root_paper.paper_id],
            claim=claim,
            frontier=frontier,
            graph_builder=graph_builder,
            trace=trace,
            is_en=is_en,
        )

        while frontier:
            item = frontier.pop()
            if item is None or item.metadata is None:
                continue

            paper = item.metadata
            await self._emit(
                review_id,
                (
                    f"[{claim.claim_id}] Hop {item.hop}: inspecting '{paper.title[:70]}'"
                    if is_en
                    else f"[{claim.claim_id}] Salto {item.hop}: inspeccionando '{paper.title[:70]}'"
                ),
                progress,
                {"claim_id": claim.claim_id, "hop": item.hop, "paper_id": paper.paper_id},
            )

            if paper.is_retracted:
                trace.has_retracted_source = True
                trace.warnings.append(
                    f"Retracted article detected at hop {item.hop}: '{paper.title}'."
                    if is_en
                    else f"Artículo retractado detectado en salto {item.hop}: '{paper.title}'."
                )

            cited_doc = await self._fetch_and_parse_paper(paper)
            located: Optional[LocatedPassage] = None
            if cited_doc is not None:
                located = self.locator.locate_in_document(cited_doc, claim.text)

            if located is None:
                located = self.locator.locate_in_abstract(paper.abstract, claim.text)

            if paper.is_retracted:
                node_status = NodeStatus.RETRACTED
            elif cited_doc is None and located is None:
                node_status = NodeStatus.PAYWALL_BLOCKED
                trace.has_paywall_block = True
                trace.warnings.append(
                    f"Paywall / PDF unavailable and no sufficient abstract for '{paper.title}'."
                    if is_en
                    else f"Paywall / PDF no disponible y sin abstract suficiente para '{paper.title}'."
                )
            else:
                node_status = NodeStatus.RESOLVED
                if cited_doc is None and located is not None and located.from_abstract_only:
                    trace.warnings.append(
                        f"Full text behind paywall for '{paper.title}'; analysis based on abstract only."
                        if is_en
                        else f"Texto completo bajo paywall para '{paper.title}'; análisis basado solo en abstract."
                    )

            role = paper.source_role
            statement_in_paper: Optional[str] = None
            next_labels: list[str] = []
            is_primary = False
            reasoning: Optional[str] = None

            if located is not None:
                if item.hop >= self.max_hops:
                    if role == SourceRole.UNKNOWN and not located.from_abstract_only:
                        role = SourceRole.PRIMARY_EMPIRICAL
                    is_primary = role == SourceRole.PRIMARY_EMPIRICAL
                    statement_in_paper = located.text[:320]
                    next_labels = []
                    reasoning = f"Leaf hop ({item.hop}/{self.max_hops}): passed directly to verifier."
                else:
                    classification = await self.classifier.classify(
                        claim_text=claim.text,
                        paper=paper,
                        passages=located.candidates or [located.text],
                        from_abstract_only=located.from_abstract_only,
                    )
                    role = classification.source_role
                    is_primary = classification.is_primary_evidence or role == SourceRole.PRIMARY_EMPIRICAL
                    statement_in_paper = classification.statement_in_paper or located.text[:320]
                    next_labels = _expand_citation_labels(classification.next_cited_labels)
                    reasoning = classification.reasoning

            hop_record = TraceHop(
                hop=item.hop,
                paper=paper.model_copy(update={"source_role": role}),
                status=node_status,
                source_role=role,
                passage_text=located.text if located else None,
                passage_section=located.section if located else None,
                passage_bbox=located.bbox if located else None,
                from_abstract_only=located.from_abstract_only if located else False,
                statement_in_paper=statement_in_paper,
                citation_label=item.citation_label,
                next_cited_labels=next_labels,
                note=reasoning,
            )
            trace.hops.append(hop_record)

            graph_builder.add_node(
                hop_record.paper,
                hop=item.hop,
                status=node_status,
                claim_id=claim.claim_id,
                snippet=hop_record.passage_text,
                role_override=role,
            )
            edge_relation = (
                "retracted"
                if node_status == NodeStatus.RETRACTED
                else "paywall_blocked"
                if node_status == NodeStatus.PAYWALL_BLOCKED
                else "cites"
            )
            graph_builder.add_edge(
                item.parent_paper_id,
                paper.paper_id,
                claim_id=claim.claim_id,
                citation_label=item.citation_label,
                relation=edge_relation,
                label=item.citation_label,
                animated=edge_relation in {"retracted", "paywall_blocked"},
            )

            if (
                not paper.is_retracted
                and not is_primary
                and role in {SourceRole.BRIDGE_CITATION, SourceRole.SECONDARY_REVIEW, SourceRole.UNKNOWN}
                and next_labels
            ):
                if item.hop >= self.max_hops:
                    trace.max_depth_reached = True
                    trace.warnings.append(
                        f"Maximum hop depth ({self.max_hops}) reached at '{paper.title}'."
                        if is_en
                        else f"Límite máximo de saltos ({self.max_hops}) alcanzado en '{paper.title}'."
                    )
                else:
                    await self._enqueue_labels(
                        labels=next_labels[:2],
                        parent_paper=paper,
                        parent_doc=cited_doc,
                        next_hop=item.hop + 1,
                        ancestry=[*item.ancestry, paper.paper_id],
                        claim=claim,
                        frontier=frontier,
                        graph_builder=graph_builder,
                        trace=trace,
                        is_en=is_en,
                    )

        trace.primary_hop = self._select_primary_hop(trace.hops)
        return trace

    async def _enqueue_labels(
        self,
        *,
        labels: list[str],
        parent_paper: PaperMetadata,
        parent_doc: Optional[ParsedDocument],
        next_hop: int,
        ancestry: list[str],
        claim: ExtractedClaim,
        frontier: TraceFrontier,
        graph_builder: GraphBuilder,
        trace: ClaimTrace,
        is_en: bool = True,
    ) -> None:
        """Resolve citation labels from `parent_doc` or OpenAlex references and push into frontier."""
        parent_refs = parent_doc.references if parent_doc is not None else []
        oa_fallback_refs: Optional[list[PaperMetadata]] = None

        for label in labels:
            parsed_ref = _match_reference(label, parent_refs)
            resolved_meta = await self._resolve_reference_metadata(
                label,
                parsed_ref,
                citing_year=parent_paper.year,
                claim_text=claim.text,
                known_ancestor_ids=set(ancestry),
            )

            if resolved_meta is None and parent_doc is None and parent_paper.openalex_id:
                if oa_fallback_refs is None:
                    oa_fallback_refs = await self.openalex.get_referenced_works(
                        parent_paper.openalex_id, limit=15
                    )
                oa_candidate = self._match_label_in_oa_refs(label, oa_fallback_refs)
                if oa_candidate is not None:
                    ok, _reason = validate_citation_candidate(
                        oa_candidate,
                        citing_year=parent_paper.year,
                        label=label,
                        ref=parsed_ref,
                        claim_text=claim.text,
                        resolved_by_exact_id=False,
                    )
                    if ok:
                        resolved_meta = oa_candidate

            if resolved_meta is None:
                trace.warnings.append(
                    f"Reference could not be resolved with sufficient certainty ({label})."
                    if is_en
                    else f"Referencia no resuelta con suficiente certeza ({label})."
                )
                continue

            frontier_item = FrontierItem(
                paper_id=resolved_meta.paper_id,
                hop=next_hop,
                parent_paper_id=parent_paper.paper_id,
                citation_label=label,
                claim_id=claim.claim_id,
                metadata=resolved_meta,
                raw_reference_text=parsed_ref.raw_text if parsed_ref else None,
                doi=resolved_meta.doi,
                arxiv_id=resolved_meta.arxiv_id,
                title_guess=resolved_meta.title,
                ancestry=ancestry,
            )

            try:
                frontier.push(frontier_item)
            except CircularCitationError:
                trace.has_circular_citation = True
                trace.warnings.append(
                    f"Circular citation detected: '{parent_paper.title}' -> '{resolved_meta.title}' ({label})."
                    if is_en
                    else f"Cita circular detectada: '{parent_paper.title}' -> '{resolved_meta.title}' ({label})."
                )
                graph_builder.add_edge(
                    parent_paper.paper_id,
                    resolved_meta.paper_id,
                    claim_id=claim.claim_id,
                    citation_label=label,
                    relation="circular",
                    label=f"{label} (circular citation)" if is_en else f"{label} (cita circular)",
                    animated=True,
                )
                trace.hops.append(
                    TraceHop(
                        hop=next_hop,
                        paper=resolved_meta,
                        status=NodeStatus.CIRCULAR_CITATION,
                        source_role=resolved_meta.source_role,
                        citation_label=label,
                        note=(
                            "Circular citation: this article already appeared earlier in the citation chain."
                            if is_en
                            else "Cita circular: este artículo ya apareció previamente en la cadena."
                        ),
                    )
                )
            except MaxDepthReachedError:
                trace.max_depth_reached = True
                trace.warnings.append(
                    f"Maximum hop depth ({self.max_hops}) reached while following '{label}'."
                    if is_en
                    else f"Límite máximo de profundidad ({self.max_hops}) alcanzado al seguir '{label}'."
                )

    @staticmethod
    def _match_label_in_oa_refs(label: str, oa_refs: list[PaperMetadata]) -> Optional[PaperMetadata]:
        """Match an author-year label against OpenAlex referenced works."""
        if not oa_refs:
            return None
        year_match = _YEAR_RE.search(label)
        surnames = [s.lower() for s in _SURNAME_RE.findall(label) if s.lower() not in {"et", "al"}]
        if not surnames:
            return None
        target_surname = surnames[0]
        target_year = int(year_match.group(1)) if year_match else None
        for ref in oa_refs:
            authors_blob = " ".join(ref.authors).lower()
            if target_surname in authors_blob and (target_year is None or ref.year == target_year):
                return ref
        return None

    @staticmethod
    def _select_primary_hop(hops: list[TraceHop]) -> Optional[TraceHop]:
        """Select the strongest evidentiary hop (retracted > primary empirical > deepest resolved)."""
        if not hops:
            return None

        retracted = [h for h in hops if h.paper.is_retracted or h.status == NodeStatus.RETRACTED]
        if retracted:
            return retracted[0]

        primary = [
            h
            for h in hops
            if h.source_role == SourceRole.PRIMARY_EMPIRICAL and h.passage_text
        ]
        if primary:
            return sorted(primary, key=lambda h: h.hop, reverse=True)[0]

        with_passage = [h for h in hops if h.passage_text]
        if with_passage:
            return sorted(with_passage, key=lambda h: h.hop, reverse=True)[0]

        return hops[-1]


citation_tracer = CitationTracer()
