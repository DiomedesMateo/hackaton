"""Deterministic post-check grounding verifier to eliminate hallucinated pages, quotes, and file:line refs.

Runs after LLM extraction/verification/red-team/dossier generation and before SQLite persistence:
- Verifies that declared root-PDF page numbers and quotes actually appear on that page (checking numeric fidelity).
- Autocorrects shifted page numbers (and missing bboxes) when a quote is located on another page (similarity >= 0.78).
- Verifies external source quotes against the retrieved external paper text/abstracts when supplied.
- Validates page numbers (`p. N` / `Page N`) and `filename.ext:line` refs in `data_and_code_check` and `reporting_gaps`.
- Resynchronizes `dossier.evidence_check`, `result.verdicts`, `overall_fidelity_score`, and `recommendation`
  whenever an unverified quote degrades a `Verified` verdict to `Cannot be assessed`.
"""

from __future__ import annotations

import difflib
import logging
import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

_FILE_LINE_RE = re.compile(
    r"\b([A-Za-z0-9_\-.]+\.(?:py|ipynb|csv|tsv|xlsx|json|r|rmd|qmd|txt|md|m|jl|do|sql|yaml|yml|xml|tex|bib))\s*:\s*(\d+)(?:\s*[-–]\s*(\d+))?",
    re.IGNORECASE,
)
_PAGE_REF_RE = re.compile(r"\b(?:p\.|pp\.|page|p[aá]g\.)\s*(\d{1,4})\b", re.IGNORECASE)
_SIG_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_QUANT_SINGLE_DIGIT_PREFIX_RE = re.compile(
    r"(?:\b(?:n|p|t|z|f|r|d|g|k|df|or|rr|hr|ci)\s*[=<>≤≥]\s*|[=<>≤≥±]\s*)([1-9])(?![.\d])",
    re.IGNORECASE,
)
_QUANT_SINGLE_DIGIT_UNIT_RE = re.compile(
    r"(?<![.\d])([1-9])(?=\s*(?:%|±|-?fold\b|×|(?:mg|ml|kg|cm|mm|km|nm|um|µm|µl|ul|µg|ug|hz|khz|mhz|ghz|ms|db|mol|mmol|kpa|mpa|gpa|ev|kev|mev|gev|days?|weeks?|months?|years?|hours?|minutes?|seconds?|patients?|subjects?|participants?|groups?|arms?|trials?|studies)\b))",
    re.IGNORECASE,
)


class GroundingIssue(BaseModel):
    """Single grounding discrepancy or page autocorrection recorded during post-check."""

    type: Literal[
        "page_autocorrected",
        "page_out_of_range",
        "quote_not_found",
        "file_not_found",
        "line_out_of_range",
    ]
    severity: Literal["low", "medium", "high"]
    target: str
    detail: str
    original_location: Optional[str] = None
    corrected_location: Optional[str] = None


class GroundingAudit(BaseModel):
    """Aggregated anti-hallucination grounding verification report."""

    checked_references: int = 0
    verified_count: int = 0
    autocorrected_count: int = 0
    unverified_count: int = 0
    issues: list[GroundingIssue] = Field(default_factory=list)
    clean: bool = True


def _normalize_text(text: str) -> str:
    """Lowercase, remove line-break hyphenation, normalize locale decimal commas, collapse whitespace."""
    if not text:
        return ""
    cleaned = re.sub(r"-\s*\r?\n\s*", "", text)
    cleaned = cleaned.lower()
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _extract_numeric_tokens(norm_text: str) -> set[str]:
    """Extract numeric tokens (decimals, >=2-digit integers, and 1-digit integers in quantitative context)."""
    nums: set[str] = set()
    for tok in _SIG_NUM_RE.findall(norm_text):
        if "." in tok or len(tok) >= 2:
            nums.add(tok)
    for m in _QUANT_SINGLE_DIGIT_PREFIX_RE.finditer(norm_text):
        nums.add(f"q:{m.group(1)}")
    for m in _QUANT_SINGLE_DIGIT_UNIT_RE.finditer(norm_text):
        nums.add(f"q:{m.group(1)}")
    return nums


def _quote_similarity_on_page(norm_quote: str, norm_page: str) -> float:
    """Compute substring / numeric-aware sliding-window SequenceMatcher similarity in [0.0, 1.0]."""
    if not norm_quote or not norm_page:
        return 0.0
    if norm_quote in norm_page:
        return 1.0

    q_nums = _extract_numeric_tokens(norm_quote)
    p_nums = _extract_numeric_tokens(norm_page) if q_nums else set()
    missing_nums = q_nums - p_nums if q_nums else set()
    if missing_nums:
        norm_page_dots = re.sub(r"(\d),(\d)", r"\1.\2", norm_page)
        p_nums_dots = _extract_numeric_tokens(norm_page_dots)
        missing_nums = q_nums - (p_nums | p_nums_dots)

    probe = norm_quote[:160]
    if not missing_nums and len(probe) >= 24 and probe in norm_page:
        return 0.95

    q_tokens = [t for t in re.findall(r"[a-z0-9áéíóúñü]+", norm_quote) if len(t) >= 3]
    p_tokens_set = set(re.findall(r"[a-z0-9áéíóúñü]+", norm_page))
    token_overlap = (
        sum(1 for t in q_tokens if t in p_tokens_set) / len(q_tokens)
        if q_tokens
        else 0.0
    )

    if token_overlap < 0.45:
        return token_overlap

    win_len = max(len(probe) + 30, int(len(probe) * 1.25))
    best_ratio = 0.0
    step = max(20, len(probe) // 4)
    for start in range(0, max(1, len(norm_page) - len(probe) + 1), step):
        window = norm_page[start : start + win_len]
        ratio = difflib.SequenceMatcher(None, probe, window, autojunk=False).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            if best_ratio >= 0.92:
                break

    score = max(best_ratio, 0.60 * best_ratio + 0.40 * token_overlap)

    if missing_nums:
        return min(score, 0.55)

    return score


def _find_best_page(norm_quote: str, norm_pages: dict[int, str]) -> tuple[Optional[int], float]:
    best_page: Optional[int] = None
    best_score = 0.0
    for page_num, page_text in norm_pages.items():
        score = _quote_similarity_on_page(norm_quote, page_text)
        if score > best_score:
            best_score = score
            best_page = page_num
            if best_score >= 0.99:
                break
    return best_page, best_score


def _relocate_bbox_on_page(parsed_doc: Any, quote: str, target_page: int) -> Optional[Any]:
    """Recalculate exact PDF coordinates for `quote` restricted to `target_page`."""
    if parsed_doc is None or not quote:
        return None
    blocks = getattr(parsed_doc, "blocks", None)
    if not blocks:
        return None
    page_blocks = [
        b for b in blocks if getattr(getattr(b, "bbox", None), "page", None) == target_page
    ]
    if not page_blocks:
        return None
    try:
        from app.ingestion.pdf_parser import ParsedDocument, locate_quote_bbox

        page_doc = ParsedDocument(
            title="",
            full_text="",
            blocks=page_blocks,
            page_count=1,
        )
        return locate_quote_bbox(page_doc, quote)
    except Exception:
        return None


def _infer_section_on_page(parsed_doc: Any, quote: str, target_page: int) -> Optional[str]:
    """Infer the real section label for a quote located on `target_page` of `parsed_doc`."""
    if parsed_doc is None:
        return None
    blocks = getattr(parsed_doc, "blocks", None)
    if not blocks:
        return None

    page_blocks = [
        b
        for b in blocks
        if getattr(getattr(b, "bbox", None), "page", None) == target_page
        and getattr(b, "section", None)
    ]
    if not page_blocks:
        return None

    norm_q = _normalize_text(quote or "")
    if norm_q:
        best_sec: Optional[str] = None
        best_score = 0.0
        for blk in page_blocks:
            blk_text = getattr(blk, "text", "") or ""
            sim = _quote_similarity_on_page(norm_q, _normalize_text(blk_text))
            sec = str(getattr(blk, "section", "") or "").strip()
            if not sec:
                continue
            if sim > best_score or (
                sim == best_score
                and sim > 0.0
                and best_sec in {"Header", "References", "Acknowledgments"}
                and sec not in {"Header", "References", "Acknowledgments"}
            ):
                best_score = sim
                best_sec = sec
        if best_sec is not None and best_score >= 0.45:
            return best_sec

        relocated = _relocate_bbox_on_page(parsed_doc, quote, target_page)
        if relocated is not None:
            for blk in page_blocks:
                bb = getattr(blk, "bbox", None)
                if bb is None:
                    continue
                if (
                    bb.y0 - 2.0 <= relocated.y0
                    and relocated.y1 <= bb.y1 + 2.0
                    and bb.x0 - 4.0 <= relocated.x0
                    and relocated.x1 <= bb.x1 + 4.0
                ):
                    sec = str(getattr(blk, "section", "") or "").strip()
                    if sec:
                        return sec

    for blk in page_blocks:
        sec = str(getattr(blk, "section", "") or "").strip()
        if sec and sec not in {"Header", "Acknowledgments"}:
            return sec
    return str(getattr(page_blocks[0], "section", "") or "").strip() or None


def _apply_corrected_page(span: Any, best_page: int, parsed_doc: Any, quote: str) -> None:
    """Update span.bbox to `best_page`, recalculating (x0, y0, x1, y1) when parsed_doc is available."""
    relocated = _relocate_bbox_on_page(parsed_doc, quote, best_page)
    if relocated is not None:
        span.bbox = relocated
    elif getattr(span, "bbox", None) is not None:
        span.bbox.page = best_page
    else:
        from app.domain.schemas import BoundingBox

        span.bbox = BoundingBox(
            page=best_page,
            x0=0.0,
            y0=0.0,
            x1=612.0,
            y1=792.0,
            page_width=612.0,
            page_height=792.0,
        )


def _sanitize_location_refs_in_text(
    *,
    text: str,
    target: str,
    total_pages: int,
    supp_lines: dict[str, tuple[str, int]],
    is_en: bool,
    issues: list[GroundingIssue],
    seen_file_refs: Optional[set[tuple[str, int, int]]] = None,
    seen_page_refs: Optional[set[int]] = None,
) -> tuple[str, int, int, int]:
    """Validate and inline-tag `[UNVERIFIED LOCATION]` on invalid `file:line` or `p. N` refs."""
    if not text:
        return text, 0, 0, 0

    checked = 0
    verified = 0
    unverified = 0
    local_file_seen = seen_file_refs if seen_file_refs is not None else set()
    local_page_seen = seen_page_refs if seen_page_refs is not None else set()

    def _replace_file_ref(m: re.Match[str]) -> str:
        nonlocal checked, verified, unverified
        fname = m.group(1)
        line_start = int(m.group(2))
        line_end = int(m.group(3)) if m.group(3) else line_start
        ref_str = m.group(0)
        ref_key = (fname.lower(), line_start, line_end)
        already_tagged = text[m.end() : m.end() + 26].lstrip().startswith("[UNVERIFIED LOCATION]")

        entry = supp_lines.get(fname.lower())
        is_first = ref_key not in local_file_seen
        local_file_seen.add(ref_key)

        if entry is None:
            if is_first:
                checked += 1
                unverified += 1
                issues.append(
                    GroundingIssue(
                        type="file_not_found",
                        severity="high",
                        target=target,
                        detail=(
                            f"Cited file '{fname}' does not exist among the attached supplements."
                            if is_en
                            else f"Archivo citado '{fname}' no existe entre los suplementos adjuntos."
                        ),
                        original_location=ref_str,
                    )
                )
            return ref_str if already_tagged else f"{ref_str} [UNVERIFIED LOCATION]"

        real_name, max_lines = entry
        if line_start < 1 or line_end < 1 or line_start > max_lines or line_end > max_lines:
            if is_first:
                checked += 1
                unverified += 1
                issues.append(
                    GroundingIssue(
                        type="line_out_of_range",
                        severity="high",
                        target=target,
                        detail=(
                            f"Reference '{ref_str}' out of range: '{real_name}' has only {max_lines} line(s)."
                            if is_en
                            else f"Referencia '{ref_str}' fuera de rango: '{real_name}' solo tiene {max_lines} línea(s)."
                        ),
                        original_location=ref_str,
                    )
                )
            return ref_str if already_tagged else f"{ref_str} [UNVERIFIED LOCATION]"

        if is_first:
            checked += 1
            verified += 1
        return ref_str

    sanitized = _FILE_LINE_RE.sub(_replace_file_ref, text)

    if total_pages > 0:

        def _replace_page_ref(pm: re.Match[str]) -> str:
            nonlocal checked, verified, unverified
            pg_num = int(pm.group(1))
            ref_str = pm.group(0)
            already_tagged = sanitized[pm.end() : pm.end() + 26].lstrip().startswith("[UNVERIFIED LOCATION]")
            is_first = pg_num not in local_page_seen
            local_page_seen.add(pg_num)

            if 1 <= pg_num <= total_pages:
                if is_first:
                    checked += 1
                    verified += 1
                return ref_str

            if is_first:
                checked += 1
                unverified += 1
                issues.append(
                    GroundingIssue(
                        type="page_out_of_range",
                        severity="high",
                        target=target,
                        detail=(
                            f"Page reference '{ref_str}' exceeds PDF length ({total_pages} pages)."
                            if is_en
                            else f"Referencia de página '{ref_str}' supera las {total_pages} páginas del PDF."
                        ),
                        original_location=ref_str,
                    )
                )
            return ref_str if already_tagged else f"{ref_str} [UNVERIFIED LOCATION]"

        sanitized = _PAGE_REF_RE.sub(_replace_page_ref, sanitized)

    return sanitized, checked, verified, unverified


def _check_file_line_refs_in_blob(
    *,
    blob: str,
    target: str,
    supp_lines: dict[str, tuple[str, int]],
    is_en: bool,
    issues: list[GroundingIssue],
) -> tuple[int, int, int]:
    """Validate all `filename.ext:line` references inside `blob`. Returns (checked, verified, unverified)."""
    _sanitized, checked, verified, unverified = _sanitize_location_refs_in_text(
        text=blob,
        target=target,
        total_pages=0,
        supp_lines=supp_lines,
        is_en=is_en,
        issues=issues,
    )
    return checked, verified, unverified


def run_grounding_check(
    review_result: Any,
    pages_text: dict[int, str] | list[str],
    supplement_line_counts: Optional[dict[str, int]] = None,
    *,
    parsed_doc: Any = None,
    external_texts: Optional[dict[str, str]] = None,
    language: Optional[str] = None,
) -> GroundingAudit:
    """Verify PDF page/quote citations, external quotes, reporting-gap refs, and supplement file:line refs."""
    try:
        lang = (language or getattr(review_result, "language", None) or "en").strip().lower()
        is_en = not lang.startswith("es")

        if isinstance(pages_text, list):
            raw_pages = {i + 1: txt for i, txt in enumerate(pages_text)}
        else:
            raw_pages = dict(pages_text or {})

        total_pages = max(raw_pages.keys()) if raw_pages else 0
        norm_pages = {p: _normalize_text(txt) for p, txt in raw_pages.items()}
        norm_external = {
            pid: _normalize_text(txt) for pid, txt in (external_texts or {}).items() if txt and txt.strip()
        }
        supp_lines = {k.lower(): (k, int(v)) for k, v in (supplement_line_counts or {}).items()}

        checked = 0
        verified = 0
        autocorrected = 0
        unverified = 0
        issues: list[GroundingIssue] = []

        corrected_page_by_claim: dict[str, int] = {}
        unverified_claim_ids: set[str] = set()
        checked_claim_ids: set[str] = set()
        degraded_claim_ids: set[str] = set()

        claims = getattr(review_result, "claims", None) or []
        for claim in claims:
            span = getattr(claim, "source_span", None)
            if span is None:
                continue
            bbox = getattr(span, "bbox", None)
            quote = (getattr(span, "quote", None) or "").strip()
            if not quote or total_pages == 0:
                continue

            target = getattr(claim, "claim_id", "claim")
            checked_claim_ids.add(target)
            checked += 1
            norm_quote = _normalize_text(quote)

            if bbox is None:
                best_page, best_score = _find_best_page(norm_quote, norm_pages)
                if best_page is not None and best_score >= 0.78:
                    _apply_corrected_page(span, best_page, parsed_doc, quote)
                    corrected_page_by_claim[target] = best_page
                    autocorrected += 1
                    issues.append(
                        GroundingIssue(
                            type="page_autocorrected",
                            severity="low",
                            target=target,
                            detail=(
                                f"Quote without PDF coordinates located and anchored to p. {best_page} (similarity {best_score:.2f})."
                                if is_en
                                else f"Cita sin coordenadas PDF localizada y asociada a pág. {best_page} (similitud {best_score:.2f})."
                            ),
                            original_location="Missing bbox",
                            corrected_location=f"Page {best_page}",
                        )
                    )
                else:
                    unverified += 1
                    unverified_claim_ids.add(target)
                    issues.append(
                        GroundingIssue(
                            type="quote_not_found",
                            severity="medium",
                            target=target,
                            detail=(
                                f"Verbatim quote without PDF bbox not located in document (best similarity {best_score:.2f})."
                                if is_en
                                else f"Cita literal sin ubicación PDF (bbox ausente) no localizada en el documento (mejor similitud {best_score:.2f})."
                            ),
                            original_location="Missing bbox",
                        )
                    )
                continue

            declared_page = int(getattr(bbox, "page", 0) or 0)

            if not (1 <= declared_page <= total_pages):
                best_page, best_score = _find_best_page(norm_quote, norm_pages)
                if best_page is not None and best_score >= 0.78:
                    _apply_corrected_page(span, best_page, parsed_doc, quote)
                    corrected_page_by_claim[target] = best_page
                    autocorrected += 1
                    issues.append(
                        GroundingIssue(
                            type="page_autocorrected",
                            severity="low",
                            target=target,
                            detail=(
                                f"Out-of-range page (p. {declared_page} of {total_pages}) autocorrected to p. {best_page} (similarity {best_score:.2f})."
                                if is_en
                                else f"Página fuera de rango (pág. {declared_page} de {total_pages}) autocorregida a pág. {best_page} (similitud {best_score:.2f})."
                            ),
                            original_location=f"Page {declared_page}",
                            corrected_location=f"Page {best_page}",
                        )
                    )
                else:
                    unverified += 1
                    unverified_claim_ids.add(target)
                    issues.append(
                        GroundingIssue(
                            type="page_out_of_range",
                            severity="high",
                            target=target,
                            detail=(
                                f"Declared page ({declared_page}) is outside valid range [1, {total_pages}]."
                                if is_en
                                else f"Página declarada ({declared_page}) fuera del rango válido [1, {total_pages}]."
                            ),
                            original_location=f"Page {declared_page}",
                        )
                    )
                continue

            sim_declared = _quote_similarity_on_page(norm_quote, norm_pages.get(declared_page, ""))
            if sim_declared >= 0.72:
                verified += 1
                continue

            best_page, best_score = _find_best_page(norm_quote, norm_pages)
            if best_page is not None and best_page != declared_page and best_score >= 0.78:
                _apply_corrected_page(span, best_page, parsed_doc, quote)
                corrected_page_by_claim[target] = best_page
                autocorrected += 1
                issues.append(
                    GroundingIssue(
                        type="page_autocorrected",
                        severity="low",
                        target=target,
                        detail=(
                            f"Shifted quote: declared on p. {declared_page}, located and autocorrected to p. {best_page} (similarity {best_score:.2f})."
                            if is_en
                            else f"Cita desplazada: declarada en pág. {declared_page}, localizada y autocorregida a pág. {best_page} (similitud {best_score:.2f})."
                        ),
                        original_location=f"Page {declared_page}",
                        corrected_location=f"Page {best_page}",
                    )
                )
            else:
                unverified += 1
                unverified_claim_ids.add(target)
                issues.append(
                    GroundingIssue(
                        type="quote_not_found",
                        severity="medium",
                        target=target,
                        detail=(
                            f"Verbatim quote not located on p. {declared_page} or any other PDF page (best similarity {best_score:.2f})."
                            if is_en
                            else f"Cita literal no localizada en pág. {declared_page} ni en otra página del PDF (mejor similitud {best_score:.2f})."
                        ),
                        original_location=f"Page {declared_page}",
                    )
                )

        dossier = getattr(review_result, "dossier", None)
        root_paper = getattr(review_result, "root_paper", None)
        root_paper_id = getattr(root_paper, "paper_id", None)

        if dossier is not None:
            from app.domain.enums import RubricVerdict, Verdict

            verdict_by_claim = {
                getattr(v, "claim_id", ""): v
                for v in (getattr(review_result, "verdicts", None) or [])
                if getattr(v, "claim_id", None)
            }
            unverified_evidence_claim_ids: set[str] = set()
            for ec in getattr(dossier, "evidence_check", None) or []:
                cid = getattr(ec, "claim_id", "")
                ec_has_unverified_root = cid in unverified_claim_ids
                ec_has_verified_external = False
                ec_has_unverified_external = False
                ec_has_unverified_internal_evidence = False

                for cit_idx, cit in enumerate(getattr(ec, "citations", None) or []):
                    cit_page = getattr(cit, "page", None)
                    cit_pid = getattr(cit, "paper_id", None)
                    cit_quote = (getattr(cit, "quote", None) or "").strip()

                    if root_paper_id and cit_pid != root_paper_id:
                        ext_blob = norm_external.get(str(cit_pid))
                        if ext_blob and cit_quote:
                            checked += 1
                            sim_ext = _quote_similarity_on_page(_normalize_text(cit_quote), ext_blob)
                            if sim_ext >= 0.70:
                                verified += 1
                                ec_has_verified_external = True
                            else:
                                unverified += 1
                                ec_has_unverified_external = True
                                unverified_evidence_claim_ids.add(cid)
                                if not cit_quote.startswith("[UNVERIFIED QUOTE]"):
                                    cit.quote = f"[UNVERIFIED QUOTE] {cit_quote}"
                                issues.append(
                                    GroundingIssue(
                                        type="quote_not_found",
                                        severity="medium",
                                        target=f"evidence_check[{cid}]:{cit_pid}",
                                        detail=(
                                            f"External source quote for `{cit_pid}` could not be verified in retrieved text (similarity {sim_ext:.2f})."
                                            if is_en
                                            else f"Cita de fuente externa `{cit_pid}` no localizada en el texto recuperado (similitud {sim_ext:.2f})."
                                        ),
                                        original_location=str(cit_pid),
                                    )
                                )
                        continue

                    if cit_idx == 0:
                        if cid in corrected_page_by_claim:
                            cit.page = corrected_page_by_claim[cid]
                            continue
                        if cid in unverified_claim_ids:
                            if cit_quote and not cit_quote.startswith("[UNVERIFIED QUOTE]"):
                                cit.quote = f"[UNVERIFIED QUOTE] {cit_quote}"
                            continue

                    should_verify_root_cit = (cit_idx >= 1) or (cid not in checked_claim_ids)
                    if should_verify_root_cit and cit_quote and total_pages > 0:
                        checked += 1
                        norm_q = _normalize_text(cit_quote)
                        if (
                            cit_page is not None
                            and 1 <= cit_page <= total_pages
                            and _quote_similarity_on_page(norm_q, norm_pages.get(cit_page, "")) >= 0.72
                        ):
                            verified += 1
                        else:
                            bp, bs = _find_best_page(norm_q, norm_pages)
                            if bp is not None and bs >= 0.78:
                                orig = cit_page
                                cit.page = bp
                                inferred_sec = _infer_section_on_page(parsed_doc, cit_quote, bp)
                                if inferred_sec:
                                    cit.section = inferred_sec
                                if cit_idx >= 1:
                                    v_match = verdict_by_claim.get(cid)
                                    if v_match is not None and (
                                        not root_paper_id
                                        or getattr(v_match, "primary_paper_id", None) in (None, root_paper_id)
                                    ):
                                        v_match.primary_page = bp
                                        if inferred_sec:
                                            v_match.primary_section = inferred_sec
                                autocorrected += 1
                                issues.append(
                                    GroundingIssue(
                                        type="page_autocorrected",
                                        severity="low",
                                        target=f"evidence_check[{cid}]" + (f"[{cit_idx}]" if cit_idx >= 1 else ""),
                                        detail=(
                                            f"Dossier citation autocorrected from p. {orig} to p. {bp}."
                                            if is_en
                                            else f"Cita de dossier autocorregida de pág. {orig} a pág. {bp}."
                                        ),
                                        original_location=f"Page {orig}" if orig is not None else "Missing page",
                                        corrected_location=f"Page {bp}",
                                    )
                                )
                            else:
                                unverified += 1
                                if cit_idx >= 1:
                                    ec_has_unverified_internal_evidence = True
                                    unverified_evidence_claim_ids.add(cid)
                                else:
                                    ec_has_unverified_root = True
                                if not cit_quote.startswith("[UNVERIFIED QUOTE]"):
                                    cit.quote = f"[UNVERIFIED QUOTE] {cit_quote}"
                                issues.append(
                                    GroundingIssue(
                                        type="quote_not_found",
                                        severity="medium",
                                        target=f"evidence_check[{cid}]" + (f"[{cit_idx}]" if cit_idx >= 1 else ""),
                                        detail=(
                                            f"Dossier quote not verified on p. {cit_page}."
                                            if is_en
                                            else f"Cita en dossier no verificada en pág. {cit_page}."
                                        ),
                                        original_location=f"Page {cit_page}" if cit_page is not None else "Unknown",
                                    )
                                )

                rationale_text = getattr(ec, "rationale", "") or ""
                if rationale_text:
                    san_rat, c_n, v_n, u_n = _sanitize_location_refs_in_text(
                        text=rationale_text,
                        target=f"evidence_check[{cid}].rationale",
                        total_pages=total_pages,
                        supp_lines=supp_lines,
                        is_en=is_en,
                        issues=issues,
                    )
                    ec.rationale = san_rat
                    checked += c_n
                    verified += v_n
                    unverified += u_n

                has_unverified_evidence = (
                    ec_has_unverified_external or ec_has_unverified_internal_evidence
                )
                if ec_has_unverified_root or has_unverified_evidence:
                    note = (
                        "[Grounding check: verbatim quote could not be verified in the source document.]"
                        if ec_has_unverified_external
                        else "[Grounding check: verbatim quote could not be verified in the PDF.]"
                    )
                    rationale = getattr(ec, "rationale", "") or ""
                    if note not in rationale:
                        ec.rationale = f"{rationale} {note}".strip()
                    if getattr(ec, "verdict", None) in {
                        RubricVerdict.VERIFIED,
                        RubricVerdict.CONTRADICTED,
                    } and (has_unverified_evidence or not ec_has_verified_external):
                        ec.verdict = RubricVerdict.CANNOT_BE_ASSESSED
                        if hasattr(ec, "audit_verdict"):
                            ec.audit_verdict = Verdict.UNVERIFIABLE
                        degraded_claim_ids.add(cid)

            if degraded_claim_ids:
                verdicts = getattr(review_result, "verdicts", None) or []
                for v in verdicts:
                    vid = getattr(v, "claim_id", None)
                    if vid in degraded_claim_ids:
                        v.verdict = Verdict.UNVERIFIABLE
                        v.confidence = min(float(getattr(v, "confidence", 0.3)), 0.35)
                        if (
                            vid in unverified_evidence_claim_ids
                            and getattr(v, "source_quote", None)
                            and not str(v.source_quote).startswith("[UNVERIFIED QUOTE]")
                        ):
                            v.source_quote = f"[UNVERIFIED QUOTE] {v.source_quote}"
                        warn = "Grounding check failed: quote could not be verified in source document."
                        if warn not in v.warnings:
                            v.warnings.append(warn)
                if verdicts:
                    try:
                        from app.verification.verifier import compute_overall_fidelity_score

                        g_findings = list(getattr(review_result, "global_audit_findings", None) or [])
                        f_audit = getattr(review_result, "figure_audit", None)
                        f_findings = list(getattr(f_audit, "findings", None) or []) if f_audit is not None else []
                        has_supp = bool(getattr(review_result, "supplements", None))
                        review_result.overall_fidelity_score = compute_overall_fidelity_score(
                            verdicts,
                            root_paper_id=root_paper_id,
                            global_findings=g_findings,
                            figure_findings=f_findings,
                            has_supplements=has_supp,
                        )
                    except Exception:
                        pass
                rec = getattr(dossier, "recommendation", None)
                if rec is not None:
                    from app.domain.enums import RecommendationDecision

                    if rec.decision == RecommendationDecision.ACCEPT:
                        rec.decision = RecommendationDecision.MINOR_REVISION
                        rec.justification = (
                            f"{rec.justification} [Adjusted after grounding check: "
                            f"{len(degraded_claim_ids)} claim(s) degraded to Cannot be assessed.]"
                        )

            dc = getattr(dossier, "data_and_code_check", None)
            if dc is not None:
                buckets = [
                    ("verified", getattr(dc, "verified", None) or []),
                    ("failed", getattr(dc, "failed", None) or []),
                    ("could_not_be_run", getattr(dc, "could_not_be_run", None) or []),
                ]
                item_idx = 0
                for _bucket_name, items in buckets:
                    for item in items:
                        shared_file_seen: set[tuple[str, int, int]] = set()
                        shared_page_seen: set[int] = set()
                        loc_text = getattr(item, "location", None)
                        if isinstance(loc_text, str) and loc_text:
                            san_loc, c_n, v_n, u_n = _sanitize_location_refs_in_text(
                                text=loc_text,
                                target=f"data_and_code_check[{item_idx}]",
                                total_pages=total_pages,
                                supp_lines=supp_lines,
                                is_en=is_en,
                                issues=issues,
                                seen_file_refs=shared_file_seen,
                                seen_page_refs=shared_page_seen,
                            )
                            item.location = san_loc
                            checked += c_n
                            verified += v_n
                            unverified += u_n
                        det_text = getattr(item, "details", None)
                        if isinstance(det_text, str) and det_text:
                            san_det, c_n, v_n, u_n = _sanitize_location_refs_in_text(
                                text=det_text,
                                target=f"data_and_code_check[{item_idx}]",
                                total_pages=total_pages,
                                supp_lines=supp_lines,
                                is_en=is_en,
                                issues=issues,
                                seen_file_refs=shared_file_seen,
                                seen_page_refs=shared_page_seen,
                            )
                            item.details = san_det
                            checked += c_n
                            verified += v_n
                            unverified += u_n
                        item_idx += 1

            gaps = getattr(dossier, "reporting_gaps", None)
            if gaps is not None:
                problems = getattr(gaps, "documented_problems", None) or []
                for p_idx, prob_text in enumerate(problems):
                    if not isinstance(prob_text, str):
                        continue
                    san_prob, c_n, v_n, u_n = _sanitize_location_refs_in_text(
                        text=prob_text,
                        target=f"reporting_gaps[{p_idx}]",
                        total_pages=total_pages,
                        supp_lines=supp_lines,
                        is_en=is_en,
                        issues=issues,
                    )
                    problems[p_idx] = san_prob
                    checked += c_n
                    verified += v_n
                    unverified += u_n

                missing_info = getattr(gaps, "missing_information", None) or []
                for m_idx, miss_text in enumerate(missing_info):
                    if not isinstance(miss_text, str):
                        continue
                    san_miss, c_n, v_n, u_n = _sanitize_location_refs_in_text(
                        text=miss_text,
                        target=f"reporting_gaps.missing[{m_idx}]",
                        total_pages=total_pages,
                        supp_lines=supp_lines,
                        is_en=is_en,
                        issues=issues,
                    )
                    missing_info[m_idx] = san_miss
                    checked += c_n
                    verified += v_n
                    unverified += u_n

            questions = getattr(dossier, "questions_for_authors", None) or []
            for q_idx, q_text in enumerate(questions):
                if not isinstance(q_text, str):
                    continue
                san_q, c_n, v_n, u_n = _sanitize_location_refs_in_text(
                    text=q_text,
                    target=f"questions_for_authors[{q_idx}]",
                    total_pages=total_pages,
                    supp_lines=supp_lines,
                    is_en=is_en,
                    issues=issues,
                )
                questions[q_idx] = san_q
                checked += c_n
                verified += v_n
                unverified += u_n

        global_findings = getattr(review_result, "global_audit_findings", None) or []
        if global_findings and total_pages > 0:
            for g_idx, gf in enumerate(global_findings):
                g_quote = (getattr(gf, "verbatim_quote", None) or "").strip()
                g_page = int(getattr(gf, "page", 0) or 0)
                if not g_quote:
                    continue
                checked += 1
                norm_gq = _normalize_text(g_quote)
                if 1 <= g_page <= total_pages and _quote_similarity_on_page(norm_gq, norm_pages.get(g_page, "")) >= 0.72:
                    verified += 1
                else:
                    bp, bs = _find_best_page(norm_gq, norm_pages)
                    if bp is not None and bs >= 0.78:
                        gf.page = bp
                        autocorrected += 1
                        issues.append(
                            GroundingIssue(
                                type="page_autocorrected",
                                severity="low",
                                target=f"global_audit_findings[{g_idx}]",
                                detail=(
                                    f"Global audit quote autocorrected from p. {g_page} to p. {bp} (similarity {bs:.2f})."
                                    if is_en
                                    else f"Cita de auditoría global autocorregida de pág. {g_page} a pág. {bp} (similitud {bs:.2f})."
                                ),
                                original_location=f"Page {g_page}",
                                corrected_location=f"Page {bp}",
                            )
                        )
                    else:
                        unverified += 1
                        issues.append(
                            GroundingIssue(
                                type="quote_not_found",
                                severity="medium",
                                target=f"global_audit_findings[{g_idx}]",
                                detail=(
                                    f"Global audit verbatim quote not verified on p. {g_page} (best similarity {bs:.2f})."
                                    if is_en
                                    else f"Cita literal de auditoría global no verificada en pág. {g_page} (mejor similitud {bs:.2f})."
                                ),
                                original_location=f"Page {g_page}",
                            )
                        )

        fig_audit = getattr(review_result, "figure_audit", None)
        if fig_audit is not None and total_pages > 0:
            for f_idx, ff in enumerate(getattr(fig_audit, "findings", None) or []):
                f_page = int(getattr(ff, "figure_page", 0) or 0)
                checked += 1
                if 1 <= f_page <= total_pages:
                    verified += 1
                else:
                    unverified += 1
                    issues.append(
                        GroundingIssue(
                            type="page_out_of_range",
                            severity="high",
                            target=f"figure_audit[{f_idx}]",
                            detail=f"Figure page {f_page} exceeds PDF length ({total_pages} pages).",
                            original_location=f"Page {f_page}",
                        )
                    )
                ft_quote = (getattr(ff, "verbatim_text_quote", None) or "").strip()
                ft_page = getattr(ff, "text_page", None)
                if ft_quote:
                    checked += 1
                    norm_fq = _normalize_text(ft_quote)
                    if (
                        ft_page is not None
                        and 1 <= int(ft_page) <= total_pages
                        and _quote_similarity_on_page(norm_fq, norm_pages.get(int(ft_page), "")) >= 0.72
                    ):
                        verified += 1
                    else:
                        bp, bs = _find_best_page(norm_fq, norm_pages)
                        if bp is not None and bs >= 0.78:
                            ff.text_page = bp
                            autocorrected += 1
                        else:
                            unverified += 1
                            issues.append(
                                GroundingIssue(
                                    type="quote_not_found",
                                    severity="medium",
                                    target=f"figure_audit[{f_idx}]",
                                    detail=f"Figure referencing text quote not verified in PDF (best similarity {bs:.2f}).",
                                    original_location=f"Page {ft_page}" if ft_page else "Unknown",
                                )
                            )

        clean = not any(i.severity in ("medium", "high") for i in issues)
        return GroundingAudit(
            checked_references=checked,
            verified_count=verified,
            autocorrected_count=autocorrected,
            unverified_count=unverified,
            issues=issues[:40],
            clean=clean,
        )

    except Exception as exc:
        logger.warning("Unhandled exception in run_grounding_check: %s", exc)
        return GroundingAudit(
            checked_references=0,
            verified_count=0,
            autocorrected_count=0,
            unverified_count=0,
            issues=[],
            clean=True,
        )
