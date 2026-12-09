"""PyMuPDF-based scientific PDF parser preserving sections, tables, references, and bounding boxes."""

from __future__ import annotations

import difflib
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import pymupdf as fitz
from pydantic import BaseModel, Field

from app.domain.schemas import BoundingBox


class ParsedLine(BaseModel):
    """Single visual text line inside a PDF block with its exact bounding box."""

    text: str
    bbox: BoundingBox


class ParsedBlock(BaseModel):
    """Single layout text block with section tag, block bbox, and per-line bboxes."""

    block_id: str
    text: str
    section: str
    bbox: BoundingBox
    lines: list[ParsedLine] = Field(default_factory=list)


class ParsedTable(BaseModel):
    """Extracted table rendered as compact Markdown with PDF coordinates."""

    page: int = Field(..., ge=1)
    markdown: str
    bbox: BoundingBox


class ParsedReference(BaseModel):
    """Parsed bibliography entry with best-effort DOI, arXiv ID, and title guess."""

    label: str
    raw_text: str
    doi: Optional[str] = None
    arxiv_id: Optional[str] = None
    title_guess: Optional[str] = None


class ParsedDocument(BaseModel):
    """Complete structured representation of a parsed scientific PDF."""

    title: str
    authors: list[str] = Field(default_factory=list)
    full_text: str
    sections: dict[str, str] = Field(default_factory=dict)
    blocks: list[ParsedBlock] = Field(default_factory=list)
    tables: list[ParsedTable] = Field(default_factory=list)
    references: list[ParsedReference] = Field(default_factory=list)
    page_count: int = 0
    is_scanned: bool = False
    avg_chars_per_page: float = 0.0
    pages_text: dict[int, str] = Field(default_factory=dict)


_SECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "Abstract",
        re.compile(r"^(?:\d+(?:\.\d+)*\.?\s+|[IVX]+\.?\s+)?(?:abstract|resumen)\b[:.\-\u2014]?", re.IGNORECASE),
    ),
    (
        "Introduction",
        re.compile(r"^(?:\d+(?:\.\d+)*\.?\s+|[IVX]+\.?\s+)?(?:introduction|introducci[oó]n)\b", re.IGNORECASE),
    ),
    (
        "Background",
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+|[IVX]+\.?\s+)?(?:background|related\s+work|literature\s+review|antecedentes|marco\s+te[oó]rico)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Methods",
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+|[IVX]+\.?\s+)?(?:materials?\s+and\s+methods?|methods?|methodology|experimental\s+(?:setup|methods?|design)|model\s+architecture|materiales\s+y\s+m[eé]todos|m[eé]todos|metodolog[ií]a)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Results",
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+|[IVX]+\.?\s+)?(?:results?(?:\s+and\s+discussion)?|experimental\s+results?|experiments?|evaluation|empirical\s+evaluation|findings?|resultados?(?:\s+y\s+discusi[oó]n)?|experimentos?|evaluaci[oó]n)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Discussion",
        re.compile(r"^(?:\d+(?:\.\d+)*\.?\s+|[IVX]+\.?\s+)?(?:discussion|discusi[oó]n)\b", re.IGNORECASE),
    ),
    (
        "Conclusion",
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+|[IVX]+\.?\s+)?(?:conclusions?(?:\s+and\s+future\s+work)?|conclusi[oó]n(?:es)?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "References",
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+|[IVX]+\.?\s+)?(?:references|bibliographic\s+references|bibliography|works\s+cited|literature\s+cited|referencias\s+bibliogr[aá]ficas|referencias|bibliograf[ií]a|literatura\s+citada|fuentes(?:\s+consultadas|\s+bibliogr[aá]ficas)?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Acknowledgments",
        re.compile(r"^(?:\d+(?:\.\d+)*\.?\s+|[IVX]+\.?\s+)?(?:acknowledg(?:e)?ments?|agradecimientos?)\b", re.IGNORECASE),
    ),
    (
        "Appendix",
        re.compile(r"^(?:[A-Z]\.?\s+)?(?:appendix|supplementary\s+material|ap[eé]ndice|anexo)\b", re.IGNORECASE),
    ),
]

_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>\]\)]+)", re.IGNORECASE)
_ARXIV_RE = re.compile(
    r"(?:arXiv\s*:\s*|arxiv\.org/(?:abs|pdf)/)(\d{4}\.\d{4,5}(?:v\d+)?|[a-z\-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?)",
    re.IGNORECASE,
)
_BRACKET_REF_START_RE = re.compile(r"^\[(\d{1,4})\]\s*")
_NUMBERED_REF_START_RE = re.compile(
    r"^(\d{1,4})([\.\)])\s+(?=[A-ZÁÉÍÓÚÑÜ]|(?:de|del|van|von)\s)",
    re.UNICODE,
)
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_QUOTED_TITLE_RE = re.compile(r"[\"\u201c]([^\"\u201d]{15,240})[\"\u201d]")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")
_PAGE_NUM_ONLY_RE = re.compile(
    r"^(?:p[aá]g(?:ina)?\.?\s*|page\s*)?\d{1,4}(?:\s*(?:/|of|de)\s*\d{1,4})?$",
    re.IGNORECASE,
)
_APA_REF_START_RE = re.compile(
    r"^(?:(?:de\s+la|del|de|van|von)\s+)?[A-ZÁÉÍÓÚÑÜ][a-zA-Záéíóúñü\-]{1,30}"
    r"(?:,\s+[A-ZÁÉÍÓÚÑÜ]\.|\s+(?:et\s+al\.|y\s+cols?\.|&|and|y)\b)",
    re.UNICODE,
)
_GENERIC_META_TITLES = frozenset(
    {
        "untitled",
        "document",
        "microsoft word",
        "manuscript",
        "article",
        "paper",
        "draft",
        "latex",
        "main",
        "preprint",
        "proof",
    }
)


def _clean_block_text(raw: str) -> str:
    """Clean hyphenated line breaks and collapse redundant whitespace inside a PDF text block."""
    text = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", raw)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return cleaned.strip()


def _normalize_for_match(text: str) -> str:
    """Normalize text for exact and fuzzy quote matching."""
    text = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", text)
    text = text.lower()
    text = _NON_ALNUM_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


_STRUCTURED_ABSTRACT_SUBHEAD_RE = re.compile(
    r"^(?:background|context|objective[s]?|purpose|aim[s]?|methods?|materials?\s+and\s+methods?|"
    r"design|setting|participants?|interventions?|measurements?|results?|findings?|conclusions?|"
    r"interpretation|significance|antecedentes|objetivos?|m[eé]todos?|resultados?|conclusi[oó]n(?:es)?)"
    r"\s*[:.\u2014\-](?:\s+|$)",
    re.IGNORECASE,
)


def _is_structured_abstract_subhead(text: str) -> bool:
    """Return True for unnumbered inline structured-abstract labels like 'Results: ...' or 'Methods:'."""
    first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    if not first_line:
        return False
    return bool(_STRUCTURED_ABSTRACT_SUBHEAD_RE.match(first_line))


def _detect_section_heading(text: str) -> Optional[str]:
    """Detect whether a block starts with or is a common academic section heading."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None

    first_line = lines[0]
    if (
        len(lines) >= 2
        and re.match(r"^(?:\d+(?:\.\d+)*\.?|[IVX]+\.?|[A-Z]\.?)$", first_line)
        and len(lines[1]) <= 90
    ):
        candidate = f"{first_line} {lines[1]}"
    else:
        candidate = first_line

    if not candidate or len(candidate) > 120:
        return None

    for canonical, pattern in _SECTION_PATTERNS:
        match = pattern.match(candidate)
        if not match:
            continue
        if canonical == "Abstract":
            return canonical
        remainder = candidate[match.end() :].strip(" .:-—")
        if len(remainder) <= 40 and not candidate.endswith("."):
            return canonical
        if len(candidate.split()) <= 6:
            return canonical
    return None


def _sort_blocks_reading_order(
    raw_blocks: list[tuple[float, float, float, float, str, int, int]],
    page_width: float,
) -> list[tuple[float, float, float, float, str, int, int]]:
    """Sort PyMuPDF text blocks respecting two-column academic layouts when present."""
    text_blocks = [b for b in raw_blocks if b[6] == 0 and b[4].strip()]
    if len(text_blocks) <= 2 or page_width <= 0:
        return sorted(text_blocks, key=lambda b: (round(b[1], 1), round(b[0], 1)))

    mid_left = page_width * 0.54
    mid_right = page_width * 0.46

    left_col: list[tuple[float, float, float, float, str, int, int]] = []
    right_col: list[tuple[float, float, float, float, str, int, int]] = []
    spanning: list[tuple[float, float, float, float, str, int, int]] = []

    for blk in text_blocks:
        x0, _y0, x1, _y1 = blk[0], blk[1], blk[2], blk[3]
        if x1 <= mid_left:
            left_col.append(blk)
        elif x0 >= mid_right:
            right_col.append(blk)
        else:
            spanning.append(blk)

    if len(left_col) >= 2 and len(right_col) >= 2:
        col_top = min(min(b[1] for b in left_col), min(b[1] for b in right_col))
        col_bottom = max(max(b[3] for b in left_col), max(b[3] for b in right_col))

        top_span = [b for b in spanning if b[1] < col_top]
        mid_span = [b for b in spanning if col_top <= b[1] <= col_bottom]
        bot_span = [b for b in spanning if b[1] > col_bottom]

        ordered: list[tuple[float, float, float, float, str, int, int]] = []
        ordered.extend(sorted(top_span, key=lambda b: (round(b[1], 1), round(b[0], 1))))
        ordered.extend(sorted(left_col, key=lambda b: (round(b[1], 1), round(b[0], 1))))
        ordered.extend(sorted(mid_span, key=lambda b: (round(b[1], 1), round(b[0], 1))))
        ordered.extend(sorted(right_col, key=lambda b: (round(b[1], 1), round(b[0], 1))))
        ordered.extend(sorted(bot_span, key=lambda b: (round(b[1], 1), round(b[0], 1))))
        return ordered

    return sorted(text_blocks, key=lambda b: (round(b[1], 1), round(b[0], 1)))


def _infer_title(doc: fitz.Document, first_page_blocks: list[ParsedBlock]) -> str:
    """Infer article title prioritizing page-1 largest-font lines while excluding section headings."""
    visual_candidate: Optional[str] = None
    if len(doc) > 0:
        try:
            page0 = doc[0]
            page_dict = page0.get_text("dict")
            max_size = 0.0
            sized_lines: list[tuple[float, float, str]] = []
            first_heading_y0: Optional[float] = None
            for blk in page_dict.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                if blk.get("bbox", [0, 0, 0, 0])[1] > page0.rect.height * 0.50:
                    continue
                for line in blk.get("lines", []):
                    direction = line.get("dir", (1.0, 0.0))
                    if isinstance(direction, (list, tuple)) and len(direction) >= 2 and abs(direction[0]) < 0.5:
                        continue
                    spans = line.get("spans", [])
                    line_text = "".join(s.get("text", "") for s in spans).strip()
                    if not line_text or len(line_text) < 3 or line_text.lower().startswith("arxiv:"):
                        continue
                    if _PAGE_NUM_ONLY_RE.match(line_text):
                        continue
                    y0 = float(line.get("bbox", [0, 0, 0, 0])[1])
                    if _detect_section_heading(line_text) is not None:
                        if first_heading_y0 is None or y0 < first_heading_y0:
                            first_heading_y0 = y0
                        continue
                    line_size = max((float(s.get("size", 0.0)) for s in spans), default=0.0)
                    sized_lines.append((line_size, y0, line_text))

            if first_heading_y0 is not None:
                eligible = [item for item in sized_lines if item[1] < first_heading_y0 - 2.0]
            else:
                eligible = sized_lines

            if eligible:
                max_size = max(item[0] for item in eligible)

            if max_size > 0:
                top_lines = [
                    (size, y0, text)
                    for size, y0, text in sorted(eligible, key=lambda item: item[1])
                    if size >= max_size - 0.6
                ]
                title_parts: list[str] = []
                prev_y0: Optional[float] = None
                gap_limit = max(max_size * 2.8, 38.0)
                for _size, y0, text in top_lines:
                    if prev_y0 is not None and (y0 - prev_y0) > gap_limit:
                        break
                    title_parts.append(text)
                    prev_y0 = y0
                candidate = re.sub(r"\s+", " ", " ".join(title_parts)).strip()
                if len(candidate) >= 6 and _detect_section_heading(candidate) is None:
                    visual_candidate = candidate[:260]
        except Exception:
            pass

    meta_title = re.sub(r"\s+", " ", (doc.metadata or {}).get("title", "").strip())
    meta_is_usable = (
        len(meta_title) >= 8
        and len(meta_title) <= 260
        and not meta_title.lower().endswith((".pdf", ".tex", ".dvi", ".doc", ".docx"))
        and meta_title.lower() not in _GENERIC_META_TITLES
        and "\\" not in meta_title
        and not meta_title.lower().startswith(("microsoft word", "untitled", "manuscript"))
    )

    if meta_is_usable:
        if not visual_candidate:
            return meta_title
        page1_norm = _normalize_for_match(" ".join(b.text for b in first_page_blocks))
        meta_tokens = [t for t in _normalize_for_match(meta_title).split() if len(t) >= 4]
        if meta_tokens and sum(1 for t in meta_tokens if t in page1_norm) / len(meta_tokens) >= 0.5:
            return meta_title

    if visual_candidate:
        return visual_candidate

    if meta_is_usable:
        return meta_title

    for blk in first_page_blocks:
        first_line = blk.text.splitlines()[0].strip()
        if len(first_line) >= 8 and _detect_section_heading(first_line) is None:
            return first_line[:240]

    return "Untitled Scientific Document"


_GENERIC_AUTHORS = frozenset(
    {
        "user",
        "admin",
        "administrator",
        "unknown",
        "anonymous",
        "author",
        "authors",
        "microsoft",
        "microsoft word",
        "latex",
        "tex",
        "pymupdf",
        "reportlab",
        "owner",
        "pc",
        "default",
    }
)
_AFFILIATION_OR_NOISE_RE = re.compile(
    r"(?:@|https?://|www\.|doi\s*:|arxiv\s*:|\b(?:university|universidad|department|departamento|"
    r"institute|instituto|hospital|school|faculty|facultad|laboratory|laboratorio|center|centre|"
    r"college|clinic|medical|division|program|correspondence|corresponding|received|accepted|"
    r"published|copyright|original\s+article|journal|volume|vol\.|issue|keywords|palabras\s+clave|"
    r"abstract|resumen|introduction|introducci[oó]n|january|february|march|april|may|june|july|"
    r"august|september|october|november|december|enero|febrero|marzo|abril|mayo|junio|julio|"
    r"agosto|septiembre|octubre|noviembre|diciembre|usa|spain|espa[ñn]a|germany|france|china|"
    r"united\s+states|united\s+kingdom|inc\.|ltd\.|street|avenue|postal|et\s+al\.)\b)",
    re.IGNORECASE,
)
_PERSON_NAME_TOKEN_RE = re.compile(
    r"^(?:[A-ZÁÉÍÓÚÑÜ]\.|[A-ZÁÉÍÓÚÑÜ][a-záéíóúñü'\-]+|de|del|la|las|los|van|von|der|da|di|el)$"
)


def _clean_author_candidate(raw: str) -> Optional[str]:
    """Normalize a single author name candidate; return None if it does not look like a person's name."""
    cleaned = re.sub(r"[\*†‡§¶#]+", "", raw)
    cleaned = re.sub(r"(?<=[A-Za-zÁÉÍÓÚÑÜáéíóúñü\.\-])[\s,]*\d+(?:\s*,\s*\d+)*\b", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,;:.()[]")
    if not cleaned or len(cleaned) < 4 or len(cleaned) > 48:
        return None
    if any(ch.isdigit() for ch in cleaned):
        return None
    if _AFFILIATION_OR_NOISE_RE.search(cleaned):
        return None
    words = cleaned.split()
    if not (2 <= len(words) <= 5):
        return None
    cap_words = sum(1 for w in words if w and w[0].isupper())
    if cap_words < 2:
        return None
    if not all(_PERSON_NAME_TOKEN_RE.match(w) for w in words):
        return None
    return cleaned


def _split_author_line(line: str) -> list[str]:
    """Split a single author byline into individual cleaned author names."""
    prep = re.sub(r"[\*†‡§¶#]+", "", line)
    prep = re.sub(r"(?<=[A-Za-zÁÉÍÓÚÑÜáéíóúñü\.\-])\s*,?\s*\d+(?:\s*,\s*\d+)*(?=\s|$|,|;)", ",", prep)
    parts = re.split(r"\s*(?:,|;|\s+and\s+|\s+y\s+|\s*&\s*)\s*", prep)
    authors: list[str] = []
    for part in parts:
        cleaned = _clean_author_candidate(part)
        if cleaned and cleaned not in authors:
            authors.append(cleaned)
    return authors


def _infer_authors(doc: fitz.Document, first_page_blocks: list[ParsedBlock], title: str) -> list[str]:
    """Infer paper authors from page-1 header lines below the title, with PDF metadata fallback."""
    norm_title = _normalize_for_match(title)
    header_blocks = [b for b in first_page_blocks if b.section == "Header"]
    extracted: list[str] = []

    for blk in header_blocks:
        for raw_line in blk.text.splitlines():
            line = raw_line.strip()
            if not line or len(line) < 4 or len(line) > 220:
                continue
            if _PAGE_NUM_ONLY_RE.match(line) or _detect_section_heading(line) is not None:
                continue
            norm_line = _normalize_for_match(line)
            if norm_line and norm_title and (norm_line in norm_title or norm_title in norm_line):
                continue
            if _AFFILIATION_OR_NOISE_RE.search(line):
                continue
            if line.endswith(".") and len(line.split()) >= 8 and not re.search(r"\b[A-Z]\.$", line):
                continue
            for name in _split_author_line(line):
                if name not in extracted:
                    extracted.append(name)
            if len(extracted) >= 15:
                break
        if len(extracted) >= 15:
            break

    if extracted:
        return extracted[:15]

    meta_author = re.sub(r"\s+", " ", (doc.metadata or {}).get("author", "").strip())
    if meta_author and meta_author.lower() not in _GENERIC_AUTHORS and not _AFFILIATION_OR_NOISE_RE.search(meta_author):
        meta_names = _split_author_line(meta_author)
        if meta_names:
            return meta_names[:15]

    return []


def _paragraph_words(text: str) -> list[str]:
    """Extract lowercase alpha words (digits stripped) for boilerplate template comparison."""
    cleaned = re.sub(r"\d+", " ", text.lower())
    return re.findall(r"[a-z0-9áéíóúñü]+", cleaned)


def _word_trigrams(words: list[str]) -> set[tuple[str, str, str]]:
    if len(words) < 3:
        return set()
    return {(words[i], words[i + 1], words[i + 2]) for i in range(len(words) - 2)}


def _is_same_boilerplate_template(
    words_a: list[str],
    trigrams_a: set[tuple[str, str, str]],
    words_b: list[str],
    trigrams_b: set[tuple[str, str, str]],
) -> bool:
    """Return True when two substantial paragraphs share the same repetitive template."""
    if words_a == words_b:
        return True
    la, lb = len(words_a), len(words_b)
    if min(la, lb) < 12:
        return False
    ratio = min(la, lb) / max(la, lb)
    if ratio < 0.68:
        return False
    if words_a[:10] == words_b[:10]:
        return True
    if not trigrams_a or not trigrams_b:
        return False
    inter = len(trigrams_a & trigrams_b)
    union = len(trigrams_a | trigrams_b)
    return (inter / max(union, 1)) >= 0.62


def deduplicate_boilerplate_blocks(
    blocks: list[ParsedBlock],
    *,
    min_chars: int = 80,
    min_pages: int = 3,
    excluded_sections: Optional[set[str]] = None,
) -> tuple[list[ParsedBlock], int]:
    """Keep only the first occurrence of paragraphs repeating across >= `min_pages` distinct pages.

    Safe for genuine papers (unique prose never repeats across 3+ pages) while reclaiming LLM
    context budget on padded/boilerplate-heavy documents. Never mutates `ParsedDocument.blocks`.
    """
    skip_secs = excluded_sections if excluded_sections is not None else {"Header", "References", "Acknowledgments"}
    clusters: list[tuple[list[str], set[tuple[str, str, str]], set[int], int]] = []
    block_cluster: dict[int, int] = {}

    for idx, blk in enumerate(blocks):
        if blk.section in skip_secs:
            continue
        txt = blk.text.strip()
        if len(txt) < min_chars:
            continue
        words = _paragraph_words(txt)
        if len(words) < 12:
            continue
        trigrams = _word_trigrams(words)
        matched_cid: Optional[int] = None
        for cid, (rep_words, rep_tri, pages_set, _first_idx) in enumerate(clusters):
            if _is_same_boilerplate_template(words, trigrams, rep_words, rep_tri):
                pages_set.add(blk.bbox.page)
                matched_cid = cid
                break
        if matched_cid is None:
            matched_cid = len(clusters)
            clusters.append((words, trigrams, {blk.bbox.page}, idx))
        block_cluster[idx] = matched_cid

    boilerplate_cids = {
        cid for cid, (_w, _t, pages_set, _first_idx) in enumerate(clusters) if len(pages_set) >= min_pages
    }
    if not boilerplate_cids:
        return list(blocks), 0

    kept: list[ParsedBlock] = []
    removed = 0
    seen_boilerplate: set[int] = set()
    for idx, blk in enumerate(blocks):
        cid = block_cluster.get(idx)
        if cid is not None and cid in boilerplate_cids:
            if cid in seen_boilerplate:
                removed += 1
                continue
            seen_boilerplate.add(cid)
        kept.append(blk)

    return kept, removed


def strip_boilerplate_from_text(text: str, blocks: list[ParsedBlock], *, min_pages: int = 3) -> str:
    """Remove paragraphs from a section text (e.g. Abstract) that match document-wide boilerplate templates."""
    if not text or not blocks:
        return text
    skip_secs = {"Header", "References", "Acknowledgments"}
    clusters: list[tuple[list[str], set[tuple[str, str, str]], set[int]]] = []
    for blk in blocks:
        if blk.section in skip_secs or len(blk.text.strip()) < 80:
            continue
        words = _paragraph_words(blk.text)
        if len(words) < 12:
            continue
        trigrams = _word_trigrams(words)
        matched = False
        for rep_words, rep_tri, pages_set in clusters:
            if _is_same_boilerplate_template(words, trigrams, rep_words, rep_tri):
                pages_set.add(blk.bbox.page)
                matched = True
                break
        if not matched:
            clusters.append((words, trigrams, {blk.bbox.page}))

    bp_templates = [(w, t) for w, t, pages in clusters if len(pages) >= min_pages]
    if not bp_templates:
        return text

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    filtered: list[str] = []
    for para in paragraphs:
        words = _paragraph_words(para)
        trigrams = _word_trigrams(words)
        if len(words) >= 12 and any(_is_same_boilerplate_template(words, trigrams, w, t) for w, t in bp_templates):
            continue
        filtered.append(para)
    return "\n\n".join(filtered) if filtered else text


def _table_rows_to_markdown(rows: list[list[Optional[str]]]) -> str:
    """Convert extracted table cells to a compact Markdown table."""
    cleaned_rows: list[list[str]] = []
    for row in rows:
        if not row:
            continue
        cells = [re.sub(r"\s+", " ", (cell or "").strip()).replace("|", "\\|") for cell in row]
        if any(cells):
            cleaned_rows.append(cells)

    if len(cleaned_rows) < 2:
        return ""

    col_count = max(len(r) for r in cleaned_rows)
    if col_count < 2:
        return ""

    normalized = [r + [""] * (col_count - len(r)) for r in cleaned_rows]
    header = "| " + " | ".join(normalized[0]) + " |"
    sep = "| " + " | ".join("---" for _ in range(col_count)) + " |"
    body = ["| " + " | ".join(r) + " |" for r in normalized[1:]]
    return "\n".join([header, sep, *body])


def _extract_doi(text: str) -> Optional[str]:
    match = _DOI_RE.search(text)
    if not match:
        return None
    return match.group(1).rstrip(".,;:)").lower()


def _extract_arxiv_id(text: str) -> Optional[str]:
    match = _ARXIV_RE.search(text)
    if not match:
        return None
    raw_id = match.group(1).rstrip(".,;:)")
    return re.sub(r"v\d+$", "", raw_id, flags=re.IGNORECASE)


def _guess_reference_title(raw_text: str) -> Optional[str]:
    """Heuristically guess the cited work title from a raw reference string."""
    quoted = _QUOTED_TITLE_RE.search(raw_text)
    if quoted:
        return re.sub(r"\s+", " ", quoted.group(1)).strip(" .")

    cleaned = _BRACKET_REF_START_RE.sub("", raw_text).strip()
    cleaned = _NUMBERED_REF_START_RE.sub("", cleaned).strip()
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    cleaned = _DOI_RE.sub("", cleaned)

    segments = [seg.strip(" ,;:") for seg in re.split(r"\.\s+", cleaned) if seg.strip()]
    if len(segments) >= 2:
        for seg in segments[1:4]:
            if len(seg) >= 18 and not seg.lower().startswith(("in ", "proc", "vol", "pp.", "arxiv")):
                return re.sub(r"\s+", " ", seg)[:240]

    year_match = _YEAR_RE.search(cleaned)
    if year_match:
        after_year = cleaned[year_match.end() :].lstrip(" ).,:")
        first_chunk = after_year.split(".")[0].strip()
        if len(first_chunk) >= 15:
            return re.sub(r"\s+", " ", first_chunk)[:240]

    return None


def _parse_references_from_blocks(blocks: list[ParsedBlock]) -> list[ParsedReference]:
    """Extract bibliography entries from the References section using practical heuristics."""
    ref_blocks = [b for b in blocks if b.section == "References"]
    if not ref_blocks:
        return []

    lines: list[str] = []
    for blk in ref_blocks:
        for line in blk.text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if not lines and _detect_section_heading(stripped) == "References":
                continue
            lines.append(stripped)

    if not lines:
        return []

    bracket_hits = sum(1 for ln in lines if _BRACKET_REF_START_RE.match(ln))
    numbered_hits = sum(1 for ln in lines if _NUMBERED_REF_START_RE.match(ln))

    entries: list[tuple[str, str]] = []
    if bracket_hits >= 1 or numbered_hits >= 1:
        use_brackets = bracket_hits >= numbered_hits
        pattern = _BRACKET_REF_START_RE if use_brackets else _NUMBERED_REF_START_RE
        current_label: Optional[str] = None
        current_parts: list[str] = []

        for ln in lines:
            m = pattern.match(ln)
            if m:
                if current_label is not None and current_parts:
                    entries.append((current_label, " ".join(current_parts)))
                num = m.group(1)
                if use_brackets:
                    current_label = f"[{num}]"
                else:
                    punct = m.group(2) if m.lastindex and m.lastindex >= 2 else "."
                    current_label = f"{num}{punct}"
                current_parts = [ln]
            elif current_label is not None:
                current_parts.append(ln)

        if current_label is not None and current_parts:
            entries.append((current_label, " ".join(current_parts)))
    else:
        apa_line_hits = sum(1 for ln in lines if _APA_REF_START_RE.match(ln))
        if apa_line_hits >= 2:
            raw_entries: list[str] = []
            current_parts = []
            for ln in lines:
                if _APA_REF_START_RE.match(ln):
                    if current_parts:
                        raw_entries.append(" ".join(current_parts))
                    current_parts = [ln]
                elif current_parts:
                    current_parts.append(ln)
                else:
                    current_parts = [ln]
            if current_parts:
                raw_entries.append(" ".join(current_parts))
        else:
            raw_entries = []
            for blk in ref_blocks:
                text = re.sub(r"\s+", " ", blk.text).strip()
                if _detect_section_heading(text) == "References" and len(text.split()) <= 6:
                    continue
                if not text:
                    continue
                is_continuation = (
                    bool(raw_entries)
                    and (
                        text[0].islower()
                        or text.lower().startswith(("http://", "https://", "doi:", "10."))
                        or (len(text) < 40 and not _YEAR_RE.search(text))
                    )
                )
                if is_continuation:
                    raw_entries[-1] = f"{raw_entries[-1]} {text}"
                elif len(text) >= 20:
                    raw_entries.append(text)

        for idx, text in enumerate(raw_entries, start=1):
            if len(text) < 20:
                continue
            year_match = _YEAR_RE.search(text)
            first_word = text.split(",")[0].split()[0] if text.split() else f"Ref{idx}"
            label = f"{first_word}, {year_match.group(1)}" if year_match else f"[{idx}]"
            entries.append((label, text))

    parsed_refs: list[ParsedReference] = []
    for label, raw in entries:
        cleaned_raw = re.sub(r"\s+", " ", raw).strip()
        if len(cleaned_raw) < 12:
            continue
        parsed_refs.append(
            ParsedReference(
                label=label,
                raw_text=cleaned_raw,
                doi=_extract_doi(cleaned_raw),
                arxiv_id=_extract_arxiv_id(cleaned_raw),
                title_guess=_guess_reference_title(cleaned_raw),
            )
        )
    return parsed_refs


def _union_bbox(a: BoundingBox, b: BoundingBox) -> BoundingBox:
    """Return the enclosing bounding box of two boxes on the same page."""
    return BoundingBox(
        page=a.page,
        x0=min(a.x0, b.x0),
        y0=min(a.y0, b.y0),
        x1=max(a.x1, b.x1),
        y1=max(a.y1, b.y1),
        page_width=a.page_width,
        page_height=a.page_height,
    )


def _union_many_bboxes(boxes: list[BoundingBox]) -> BoundingBox:
    """Return the enclosing bounding box of a non-empty list of same-page boxes."""
    result = boxes[0]
    for box in boxes[1:]:
        result = _union_bbox(result, box)
    return result


def _narrow_bbox_to_lines(matched_blocks: list[ParsedBlock], quote: str) -> BoundingBox:
    """Tighten a block-level match down to ONLY the exact PDF lines containing `quote`."""
    fallback = _union_many_bboxes([b.bbox for b in matched_blocks])
    lines: list[ParsedLine] = []
    for blk in matched_blocks:
        lines.extend(blk.lines)
    if len(lines) <= 1:
        return fallback

    norm_quote = _normalize_for_match(quote)
    if not norm_quote:
        return fallback

    norm_chars: list[str] = []
    char_line_idx: list[int] = []
    prev_was_space = True

    for idx, parsed_line in enumerate(lines):
        raw_ln = parsed_line.text.strip()
        if not raw_ln:
            continue

        hyphen_join = (
            idx + 1 < len(lines)
            and bool(re.search(r"[A-Za-z0-9ÁÉÍÓÚÑÜáéíóúñü]-$", raw_ln))
            and bool(re.match(r"^[A-Za-z0-9ÁÉÍÓÚÑÜáéíóúñü]", lines[idx + 1].text.strip()))
        )
        segment = raw_ln[:-1] if hyphen_join else raw_ln

        for ch in segment.lower():
            if ch.isalnum():
                norm_chars.append(ch)
                char_line_idx.append(idx)
                prev_was_space = False
            elif not prev_was_space:
                norm_chars.append(" ")
                char_line_idx.append(idx)
                prev_was_space = True

        if not hyphen_join and not prev_was_space:
            norm_chars.append(" ")
            char_line_idx.append(idx)
            prev_was_space = True

    while norm_chars and norm_chars[-1] == " ":
        norm_chars.pop()
        char_line_idx.pop()

    norm_joined = "".join(norm_chars)
    if not norm_joined:
        return fallback

    pos = norm_joined.find(norm_quote)
    if pos != -1:
        hit_indices = sorted(set(char_line_idx[pos : pos + len(norm_quote)]))
        if hit_indices:
            return _union_many_bboxes([lines[i].bbox for i in hit_indices])

    quote_tokens = [tok for tok in norm_quote.split() if len(tok) > 2]
    quote_token_set = set(quote_tokens)
    if not quote_token_set:
        return fallback

    max_win = min(len(lines), max(2, int(len(norm_quote) / 28) + 3))
    best_score = 0.0
    best_span: Optional[tuple[int, int]] = None

    for start in range(len(lines)):
        for end in range(start + 1, min(len(lines), start + max_win) + 1):
            window_raw = "\n".join(ln.text for ln in lines[start:end])
            norm_win = _normalize_for_match(window_raw)
            if not norm_win:
                continue
            win_tokens = set(norm_win.split())
            overlap = len(quote_token_set & win_tokens) / len(quote_token_set)
            if overlap < 0.45:
                continue
            matcher = difflib.SequenceMatcher(None, norm_quote, norm_win, autojunk=False)
            matching_chars = sum(b.size for b in matcher.get_matching_blocks())
            containment = matching_chars / max(len(norm_quote), 1)
            precision = len(quote_token_set & win_tokens) / max(len(win_tokens), 1)
            score = 0.50 * containment + 0.38 * overlap + 0.12 * precision
            if score > best_score:
                best_score = score
                best_span = (start, end)

    if best_span is not None and best_score >= 0.52:
        s, e = best_span
        return _union_many_bboxes([lines[i].bbox for i in range(s, e)])

    return fallback


def locate_quote_bbox(doc: ParsedDocument, quote: str) -> Optional[BoundingBox]:
    """Locate the PDF bounding box of a quoted passage (line-level when available, else block-level)."""
    norm_quote = _normalize_for_match(quote)
    if not norm_quote or not doc.blocks:
        return None

    normalized_blocks = [(blk, _normalize_for_match(blk.text)) for blk in doc.blocks]

    for blk, norm_blk in normalized_blocks:
        if norm_blk and norm_quote in norm_blk:
            return _narrow_bbox_to_lines([blk], quote)

    for i in range(len(normalized_blocks) - 1):
        blk_a, norm_a = normalized_blocks[i]
        blk_b, norm_b = normalized_blocks[i + 1]
        if blk_a.bbox.page == blk_b.bbox.page and norm_quote in f"{norm_a} {norm_b}":
            return _narrow_bbox_to_lines([blk_a, blk_b], quote)

    quote_tokens = [tok for tok in norm_quote.split() if len(tok) > 2]
    quote_token_set = set(quote_tokens)

    best_score = 0.0
    best_blocks: Optional[list[ParsedBlock]] = None

    def _score_candidate(norm_candidate: str) -> float:
        if not norm_candidate:
            return 0.0
        cand_tokens = set(norm_candidate.split())
        overlap = len(quote_token_set & cand_tokens) / max(len(quote_token_set), 1)
        if overlap < 0.35:
            return overlap * 0.5

        if len(norm_candidate) > len(norm_quote) * 1.4:
            matcher = difflib.SequenceMatcher(None, norm_quote, norm_candidate, autojunk=False)
            matching_chars = sum(block.size for block in matcher.get_matching_blocks())
            containment = matching_chars / max(len(norm_quote), 1)
            return 0.55 * containment + 0.45 * overlap

        seq_ratio = difflib.SequenceMatcher(None, norm_quote, norm_candidate, autojunk=False).ratio()
        return 0.55 * seq_ratio + 0.45 * overlap

    for blk, norm_blk in normalized_blocks:
        score = _score_candidate(norm_blk)
        if score > best_score:
            best_score = score
            best_blocks = [blk]

    if best_score < 0.72:
        for i in range(len(normalized_blocks) - 1):
            blk_a, norm_a = normalized_blocks[i]
            blk_b, norm_b = normalized_blocks[i + 1]
            if blk_a.bbox.page != blk_b.bbox.page:
                continue
            score = _score_candidate(f"{norm_a} {norm_b}")
            if score > best_score:
                best_score = score
                best_blocks = [blk_a, blk_b]

    return _narrow_bbox_to_lines(best_blocks, quote) if (best_blocks and best_score >= 0.52) else None


def _normalize_running_template(text: str) -> str:
    """Normalize a top/bottom margin block to detect repeating running headers/footers."""
    single = re.sub(r"\s+", " ", text).strip().lower()
    return re.sub(r"\d+", "#", single)


def _detect_running_margin_templates(
    pages_raw_blocks: list[tuple[float, float, list[tuple[float, float, float, float, str, int, int]]]],
) -> set[str]:
    """Identify short header/footer templates repeating across >=45% of pages (min 3 pages)."""
    page_count = len(pages_raw_blocks)
    if page_count < 3:
        return set()

    template_pages: dict[str, set[int]] = {}
    for page_idx, (_pw, ph, raw_blocks) in enumerate(pages_raw_blocks):
        if ph <= 0:
            continue
        top_limit = ph * 0.11
        bot_limit = ph * 0.89
        for blk in raw_blocks:
            if blk[6] != 0:
                continue
            y0, y1 = float(blk[1]), float(blk[3])
            if not (y1 <= top_limit or y0 >= bot_limit):
                continue
            cleaned = _clean_block_text(str(blk[4]))
            if not cleaned or len(cleaned) > 120:
                continue
            tmpl = _normalize_running_template(cleaned)
            if tmpl:
                template_pages.setdefault(tmpl, set()).add(page_idx)

    threshold = max(3, int(page_count * 0.45))
    return {tmpl for tmpl, pages in template_pages.items() if len(pages) >= threshold}


class PDFParser:
    """Scientific PDF parser backed by PyMuPDF (`pymupdf`)."""

    def parse(self, pdf_path: Path | str) -> ParsedDocument:
        """Parse a local PDF file into structured sections, blocks, tables, and references."""
        path = Path(pdf_path)
        if not path.is_file():
            raise FileNotFoundError(f"PDF no encontrado: {path}")

        blocks: list[ParsedBlock] = []
        tables: list[ParsedTable] = []
        sections_acc: dict[str, list[str]] = {}
        pages_text: dict[int, str] = {}
        current_section = "Header"
        image_only_pages = 0

        with fitz.open(path) as doc:
            page_count = len(doc)
            first_page_blocks: list[ParsedBlock] = []
            table_scan_deadline = time.monotonic() + 8.0
            max_table_pages = min(page_count, 35)

            pages_raw_blocks: list[
                tuple[float, float, list[tuple[float, float, float, float, str, int, int]]]
            ] = []
            pages_lines_by_bno: list[dict[int, list[ParsedLine]]] = []
            for page_idx in range(page_count):
                page = doc[page_idx]
                pw = float(page.rect.width)
                ph = float(page.rect.height)
                pnum = page_idx + 1
                pages_text[pnum] = page.get_text("text") or ""
                page_dict = page.get_text("dict")
                raw_block_tuples: list[tuple[float, float, float, float, str, int, int]] = []
                lines_by_bno: dict[int, list[ParsedLine]] = {}

                for b_idx, dblk in enumerate(page_dict.get("blocks", [])):
                    if dblk.get("type") != 0:
                        continue
                    bx0, by0, bx1, by1 = (float(c) for c in dblk.get("bbox", (0, 0, 0, 0)))
                    blk_lines: list[ParsedLine] = []
                    line_texts: list[str] = []
                    for dline in dblk.get("lines", []):
                        spans = dline.get("spans", [])
                        ltxt = "".join(str(s.get("text", "")) for s in spans).strip()
                        if not ltxt:
                            continue
                        lx0, ly0, lx1, ly1 = (float(c) for c in dline.get("bbox", (bx0, by0, bx1, by1)))
                        line_texts.append(ltxt)
                        if pw > 0 and ph > 0:
                            blk_lines.append(
                                ParsedLine(
                                    text=ltxt,
                                    bbox=BoundingBox(
                                        page=pnum,
                                        x0=round(lx0, 2),
                                        y0=round(ly0, 2),
                                        x1=round(lx1, 2),
                                        y1=round(ly1, 2),
                                        page_width=round(pw, 2),
                                        page_height=round(ph, 2),
                                    ),
                                )
                            )
                    joined_blk_text = "\n".join(line_texts)
                    if not joined_blk_text.strip():
                        continue
                    raw_block_tuples.append((bx0, by0, bx1, by1, joined_blk_text, b_idx, 0))
                    lines_by_bno[b_idx] = blk_lines

                pages_raw_blocks.append((pw, ph, raw_block_tuples))
                pages_lines_by_bno.append(lines_by_bno)
            running_templates = _detect_running_margin_templates(pages_raw_blocks)

            for page_idx in range(page_count):
                page = doc[page_idx]
                page_width, page_height, raw_blocks = pages_raw_blocks[page_idx]
                lines_by_bno = pages_lines_by_bno[page_idx]
                page_num = page_idx + 1
                ordered_blocks = _sort_blocks_reading_order(raw_blocks, page_width)

                page_text_chars = 0
                top_margin = page_height * 0.11 if page_height > 0 else 0.0
                bot_margin = page_height * 0.89 if page_height > 0 else 1e9

                for blk_idx, raw_blk in enumerate(ordered_blocks):
                    x0, y0, x1, y1, raw_text, orig_bno = (
                        float(raw_blk[0]),
                        float(raw_blk[1]),
                        float(raw_blk[2]),
                        float(raw_blk[3]),
                        str(raw_blk[4]),
                        int(raw_blk[5]),
                    )
                    cleaned = _clean_block_text(raw_text)
                    if not cleaned:
                        continue

                    in_margin = y1 <= top_margin or y0 >= bot_margin
                    if in_margin and len(cleaned) <= 120:
                        if _PAGE_NUM_ONLY_RE.match(cleaned):
                            continue
                        if running_templates and _normalize_running_template(cleaned) in running_templates:
                            continue

                    page_text_chars += len(cleaned)

                    detected = _detect_section_heading(cleaned)
                    if detected is not None:
                        if (
                            page_num == 1
                            and current_section == "Abstract"
                            and detected in {"Background", "Methods", "Results", "Conclusion"}
                            and _is_structured_abstract_subhead(cleaned)
                        ):
                            detected = None
                        else:
                            current_section = detected
                    elif page_num > 1 and current_section == "Header":
                        current_section = "Body"

                    parsed_block = ParsedBlock(
                        block_id=f"p{page_num}_b{blk_idx}",
                        text=cleaned,
                        section=current_section,
                        bbox=BoundingBox(
                            page=page_num,
                            x0=round(x0, 2),
                            y0=round(y0, 2),
                            x1=round(x1, 2),
                            y1=round(y1, 2),
                            page_width=round(page_width, 2),
                            page_height=round(page_height, 2),
                        ),
                        lines=lines_by_bno.get(orig_bno, []),
                    )
                    blocks.append(parsed_block)
                    if page_num == 1:
                        first_page_blocks.append(parsed_block)
                    sections_acc.setdefault(current_section, []).append(cleaned)

                if page_text_chars < 40:
                    try:
                        if len(page.get_images()) > 0:
                            image_only_pages += 1
                    except Exception:
                        pass

                if (
                    page_idx < max_table_pages
                    and len(tables) < 16
                    and time.monotonic() < table_scan_deadline
                ):
                    try:
                        drawings = page.get_drawings()
                        if len(drawings) <= 1200:
                            found_tables = page.find_tables()
                            for table in getattr(found_tables, "tables", []):
                                md = _table_rows_to_markdown(table.extract())
                                if not md:
                                    continue
                                tx0, ty0, tx1, ty1 = table.bbox
                                tables.append(
                                    ParsedTable(
                                        page=page_num,
                                        markdown=md,
                                        bbox=BoundingBox(
                                            page=page_num,
                                            x0=round(float(tx0), 2),
                                            y0=round(float(ty0), 2),
                                            x1=round(float(tx1), 2),
                                            y1=round(float(ty1), 2),
                                            page_width=round(page_width, 2),
                                            page_height=round(page_height, 2),
                                        ),
                                    )
                                )
                    except Exception:
                        pass

            title = _infer_title(doc, first_page_blocks)
            authors = _infer_authors(doc, first_page_blocks, title)

        sections = {sec: "\n\n".join(parts) for sec, parts in sections_acc.items()}
        full_text = "\n\n".join(blk.text for blk in blocks)
        references = _parse_references_from_blocks(blocks)
        avg_chars = round(len(full_text.strip()) / max(page_count, 1), 1)
        is_scanned = page_count > 0 and (
            len(full_text.strip()) < 20
            or (avg_chars < 100.0 and image_only_pages >= max(1, int(page_count * 0.6)))
        )

        return ParsedDocument(
            title=title,
            authors=authors,
            full_text=full_text,
            sections=sections,
            blocks=blocks,
            tables=tables,
            references=references,
            page_count=page_count,
            is_scanned=is_scanned,
            avg_chars_per_page=avg_chars,
            pages_text=pages_text,
        )


pdf_parser = PDFParser()


def infer_document_year(doc: ParsedDocument) -> Optional[int]:
    """Infer publication year of an uploaded PDF from arXiv stamps, page-1 headers, or references.

    Caps inferred years to `<= datetime.now().year` to prevent spurious future years.
    """
    max_valid_year = datetime.now().year
    page1_text = "\n".join(b.text for b in doc.blocks if b.bbox.page == 1)

    arxiv_stamp = re.search(r"arXiv\s*:\s*(\d{2})\d{2}\.\d{4,5}", page1_text, re.IGNORECASE)
    if arxiv_stamp:
        yy = int(arxiv_stamp.group(1))
        inferred = (2000 + yy) if yy <= (max_valid_year % 100) else (1900 + yy)
        if 1990 <= inferred <= max_valid_year:
            return inferred

    header_text = "\n".join(b.text for b in doc.blocks if b.bbox.page == 1 and b.section in {"Header", "Abstract"})
    header_years = [int(y) for y in _YEAR_RE.findall(header_text) if 1950 <= int(y) <= max_valid_year]
    if header_years:
        return max(header_years)

    ref_years: list[int] = []
    for ref in doc.references:
        for y in _YEAR_RE.findall(ref.raw_text):
            yi = int(y)
            if 1950 <= yi <= max_valid_year:
                ref_years.append(yi)
    if ref_years:
        return max(ref_years)

    return None


def parse_pdf(pdf_path: Path | str) -> ParsedDocument:
    """Convenience wrapper to parse a PDF using the shared PDFParser instance."""
    return pdf_parser.parse(pdf_path)
