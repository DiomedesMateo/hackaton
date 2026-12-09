"""Bounded multimodal Vision figure auditor with hash deduplication and strict text grounding.

Extracts unique substantive figures from a PDF:
- Deduplicates images by SHA-256 content hash and excludes images repeating on >= 2 pages
  (logos, journal headers, repeated decorative diagrams/flowcharts).
- Filters out small icons/banners (< 180x140 px, area < 40,000 px^2, extreme aspect ratio)
  and near-solid blank rectangles.
- Pairs each unique figure (capped at 6 per paper) with its nearby caption and referencing
  prose sentences tagged with `[p. M]` across the manuscript.
- Runs ONE single batched multimodal Vision LLM call (`strong_model`) to catch objective
  visual defects (truncated bar axes paired with exaggerated text, pie/stacked totals != 100%,
  plotted trends contradicting prose, mismatched figure values) while staying quiet on clean charts.
- Deterministically validates every finding's `figure_page` and `verbatim_text_quote` against
  `pages_text` so ungrounded visual allegations never enter the report.
"""

from __future__ import annotations

import base64
import hashlib
import inspect
import io
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Optional

import pymupdf as fitz
from pydantic import BaseModel, Field

from app.grounding import _find_best_page, _normalize_text, _quote_similarity_on_page
from app.llm.client import LLMClient, llm_client

if TYPE_CHECKING:
    from app.ingestion.pdf_parser import ParsedDocument

logger = logging.getLogger(__name__)

_FIG_REF_RE = re.compile(r"\b(?:Fig(?:ure|\.)?|Figura)\s*(\d+[A-Za-z]?)\b", re.IGNORECASE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

PROMPT_AUDIT_FIGURES = """You are a forensic scientific figure auditor examining unique figures extracted from a scientific manuscript alongside their captions and referencing prose (`[p. M]`).

Your mission is strictly objective visual verification:
Check each figure against its own visual geometry/labels AND against the referencing prose for clear, verifiable defects:
1. `impossible_proportions`: pie charts or 100%-stacked charts whose labeled percentages do NOT sum to 100% (beyond ±2% rounding tolerance).
2. `truncated_axis`: a bar chart with a non-zero truncated Y-axis baseline that visually exaggerates small differences, especially when prose claims a large or multi-fold difference (e.g., "several times larger", "doubled").
3. `text_figure_contradiction`: a plotted trend, direction, peak/drop, or numeric value directly contradicting what the referencing prose claims (e.g., prose claims "increases constantly" while the plotted curve oscillates up and down).
4. `missing_control_or_baseline`: a time-course or intervention figure claiming causal effect with no control/baseline group plotted when the text asserts causality from that curve alone.
5. `misleading_scale`: mislabeled axes, mismatched units, or severe scale distortion contradicting text interpretation.

STRICT ANTI-FALSE-POSITIVE & GROUNDING RULES (MANDATORY):
- **Clean papers stay clean:** For valid, honest scientific figures (standard bar/line/scatter plots, Kaplan-Meier curves, gel/microscopy panels, genomic plots, heatmaps, diagrams with consistent text), return `findings = []`! NEVER nitpick aesthetics, font sizes, or standard zoom ranges when the text accurately states the real difference.
- **Exact visual evidence:** In `visual_evidence`, state the exact numbers, axis bounds, or slice labels read directly from the image (e.g., "Y-axis starts at 11.00 and ends at 13.00; bars are 12.1, 12.9, 11.8, 11.9" or "Pie slices: 35% + 30% + 25% + 20% = 110%").
- **Exact verbatim text quote:** Whenever referencing a contradicting claim in the manuscript, copy `verbatim_text_quote` WORD-FOR-WORD in the manuscript's ORIGINAL LANGUAGE from the provided referencing context and set `text_page` to the exact integer from `[p. M]`. NEVER translate or invent quotes; leave `verbatim_text_quote` as `null` if the defect is purely self-contained inside the image (e.g., pie labels summing to 110% with no text quote needed).
- Complete `reasoning_steps` before emitting `findings`."""


class FigureFinding(BaseModel):
    """Single grounded visual/figure inconsistency detected by multimodal Vision audit."""

    figure_label: str = Field(..., description='Figure identifier, e.g. "Figure 1" or "Figura 3"')
    figure_page: int = Field(..., ge=1)
    issue_type: Literal[
        "truncated_axis",
        "impossible_proportions",
        "text_figure_contradiction",
        "missing_control_or_baseline",
        "misleading_scale",
        "other_visual_defect",
    ]
    severity: Literal["medium", "high"]
    text_page: Optional[int] = Field(default=None, ge=1)
    verbatim_text_quote: Optional[str] = None
    visual_evidence: str = Field(..., min_length=8)
    problem: str = Field(..., min_length=12)
    author_question: Optional[str] = None


class FigureAudit(BaseModel):
    """Aggregated multimodal visual audit report over unique figures in the PDF."""

    figures_total_in_pdf: int = 0
    figures_skipped_duplicates_or_icons: int = 0
    figures_inspected: int = 0
    findings: list[FigureFinding] = Field(default_factory=list)
    clean: bool = True
    checked: bool = False
    summary: str = ""


class _FigureAuditLLMOutput(BaseModel):
    """Reasoning-first structured Vision output for batched figure auditing."""

    reasoning_steps: list[str] = Field(default_factory=list)
    findings: list[FigureFinding] = Field(default_factory=list)


@dataclass
class _ExtractedFigure:
    page: int
    width: int
    height: int
    sha256: str
    png_b64: str
    figure_label: str
    referencing_context: str
    priority: int


def _encode_figure_png_b64(img_bytes: bytes, *, max_width: int = 768) -> Optional[tuple[str, int, int]]:
    """Decode image, verify non-blank variance, downscale if > max_width, and return (base64_png, w, h)."""
    try:
        from PIL import Image, ImageStat

        with Image.open(io.BytesIO(img_bytes)) as img:
            w, h = img.size
            if w < 180 or h < 140 or (w * h) < 40_000:
                return None
            aspect = max(w / max(h, 1), h / max(w, 1))
            if aspect > 5.5:
                return None
            gray = img.convert("L")
            stat = ImageStat.Stat(gray)
            if stat.stddev and stat.stddev[0] < 4.0:
                return None

            rgb = img.convert("RGB")
            if w > max_width:
                new_h = max(1, int(round(h * (max_width / w))))
                rgb = rgb.resize((max_width, new_h), Image.Resampling.LANCZOS)
                w, h = rgb.size

            out = io.BytesIO()
            rgb.save(out, format="PNG", optimize=True)
            b64 = base64.b64encode(out.getvalue()).decode("ascii")
            return b64, w, h
    except Exception:
        return None


def _collect_figure_context(
    page_num: int,
    pages_text: dict[int, str],
    parsed_doc: Optional[ParsedDocument],
) -> tuple[str, str, int]:
    """Identify the likely figure label and collect referencing prose sentences tagged with `[p. M]`."""
    page_txt = (pages_text.get(page_num) or "").strip()
    prev_txt = (pages_text.get(page_num - 1) or "").strip()
    next_txt = (pages_text.get(page_num + 1) or "").strip()

    own_refs = _FIG_REF_RE.findall(page_txt)
    prev_refs = _FIG_REF_RE.findall(prev_txt)
    candidate_nums: list[str] = []
    for num in own_refs + prev_refs:
        if num not in candidate_nums:
            candidate_nums.append(num)

    ref_lines: list[str] = []
    seen_lines: set[str] = set()
    if candidate_nums:
        primary_num = own_refs[0] if own_refs else prev_refs[0]
        fig_label = f"Figure {primary_num}"
        target_pat = re.compile(
            rf"\b(?:Fig(?:ure|\.)?|Figura)\s*{re.escape(primary_num)}\b",
            re.IGNORECASE,
        )
        for pg, txt in sorted(pages_text.items()):
            if not txt:
                continue
            compact = re.sub(r"\s+", " ", txt)
            for sent in _SENTENCE_SPLIT_RE.split(compact):
                s = sent.strip()
                if len(s) < 12:
                    continue
                if target_pat.search(s):
                    key = s.lower()[:120]
                    if key not in seen_lines:
                        seen_lines.add(key)
                        ref_lines.append(f"[p. {pg}] {s[:360]}")
    else:
        fig_label = f"Figure on p. {page_num}"

    if parsed_doc is not None and parsed_doc.blocks:
        from app.ingestion.pdf_parser import deduplicate_boilerplate_blocks

        clean_blocks, _ = deduplicate_boilerplate_blocks(parsed_doc.blocks)
        for blk in clean_blocks:
            if blk.bbox.page == page_num and blk.section not in {"References", "Acknowledgments"}:
                snippet = " ".join(blk.text.split())
                if len(snippet) >= 15 and snippet.lower()[:120] not in seen_lines:
                    seen_lines.add(snippet.lower()[:120])
                    ref_lines.append(f"[p. {page_num}] {snippet[:360]}")
    elif page_txt:
        compact = " ".join(page_txt.split())[:600]
        ref_lines.append(f"[p. {page_num}] {compact}")

    if not ref_lines and next_txt:
        ref_lines.append(f"[p. {page_num + 1}] {' '.join(next_txt.split())[:360]}")

    priority = 0
    if own_refs:
        priority += 3
    elif prev_refs:
        priority += 2
    if ref_lines:
        priority += 1
    if parsed_doc is not None and parsed_doc.blocks:
        page_secs = {b.section for b in parsed_doc.blocks if b.bbox.page == page_num}
        if page_secs & {"Results", "Methods", "Discussion"}:
            priority += 2

    context_str = "\n".join(ref_lines[:6])[:1400]
    return fig_label, context_str, priority


def extract_unique_figures(
    pdf_path: Path,
    pages_text: dict[int, str],
    parsed_doc: Optional[ParsedDocument] = None,
    *,
    max_figures: int = 6,
    max_pages: int = 40,
) -> tuple[list[_ExtractedFigure], int, int]:
    """Extract up to `max_figures` unique substantive figures after hash-dedup & icon/logo filtering.

    Returns `(selected_figures, total_images_in_pdf, skipped_count)`.
    """
    total_images = 0
    skipped = 0

    raw_entries: list[tuple[int, str, bytes]] = []
    hash_pages: dict[str, set[int]] = {}

    with fitz.open(pdf_path) as doc:
        scan_pages = min(len(doc), max_pages)
        for page_idx in range(scan_pages):
            page_num = page_idx + 1
            try:
                imgs = doc[page_idx].get_images(full=True)
            except Exception:
                continue
            seen_on_page: set[str] = set()
            for info in imgs:
                total_images += 1
                xref = int(info[0])
                try:
                    extracted = doc.extract_image(xref)
                    img_bytes = extracted.get("image") if extracted else None
                    if not img_bytes:
                        skipped += 1
                        continue
                    h = hashlib.sha256(img_bytes).hexdigest()
                    hash_pages.setdefault(h, set()).add(page_num)
                    if h not in seen_on_page:
                        seen_on_page.add(h)
                        raw_entries.append((page_num, h, img_bytes))
                except Exception:
                    skipped += 1
                    continue

    candidates: list[_ExtractedFigure] = []
    seen_hashes: set[str] = set()
    for page_num, h, img_bytes in raw_entries:
        if len(hash_pages.get(h, ())) >= 2 or h in seen_hashes:
            skipped += 1
            continue
        seen_hashes.add(h)
        encoded = _encode_figure_png_b64(img_bytes)
        if encoded is None:
            skipped += 1
            continue
        b64, w, h_px = encoded
        fig_label, ref_ctx, prio = _collect_figure_context(page_num, pages_text, parsed_doc)
        candidates.append(
            _ExtractedFigure(
                page=page_num,
                width=w,
                height=h_px,
                sha256=h,
                png_b64=b64,
                figure_label=fig_label,
                referencing_context=ref_ctx,
                priority=prio,
            )
        )

    candidates.sort(key=lambda f: (-f.priority, f.page))
    selected = sorted(candidates[:max_figures], key=lambda f: f.page)
    return selected, total_images, skipped


def _ground_figure_findings(
    findings: list[FigureFinding],
    pages_text: dict[int, str],
    valid_figure_pages: set[int],
) -> list[FigureFinding]:
    """Deterministically verify figure_page and verbatim_text_quote against pages_text."""
    total_pages = max(pages_text.keys()) if pages_text else 0
    norm_pages = {p: _normalize_text(txt) for p, txt in pages_text.items()}
    grounded: list[FigureFinding] = []

    for f in findings:
        if total_pages > 0 and not (1 <= f.figure_page <= total_pages):
            continue
        if valid_figure_pages and f.figure_page not in valid_figure_pages:
            nearby = [vp for vp in valid_figure_pages if abs(vp - f.figure_page) <= 1]
            if nearby:
                f = f.model_copy(update={"figure_page": nearby[0]})
            else:
                continue

        quote = (f.verbatim_text_quote or "").strip()
        if quote and norm_pages:
            norm_q = _normalize_text(quote)
            verified_page: Optional[int] = None
            if f.text_page is not None and 1 <= f.text_page <= total_pages:
                if _quote_similarity_on_page(norm_q, norm_pages.get(f.text_page, "")) >= 0.72:
                    verified_page = f.text_page
            if verified_page is None:
                bp, bs = _find_best_page(norm_q, norm_pages)
                if bp is not None and bs >= 0.78:
                    verified_page = bp

            if verified_page is not None:
                f = f.model_copy(update={"text_page": verified_page})
            else:
                if f.issue_type == "text_figure_contradiction":
                    continue
                f = f.model_copy(update={"verbatim_text_quote": None, "text_page": None})

        grounded.append(f)

    return grounded


async def run_figure_audit(
    pdf_path: Path,
    pages_text: dict[int, str],
    *,
    parsed_doc: Optional[ParsedDocument] = None,
    client: Optional[LLMClient] = None,
    language: str = "en",
    max_figures: int = 6,
) -> FigureAudit:
    """Inspect up to `max_figures` unique substantive figures via one batched multimodal Vision call."""
    is_en = not (language or "en").strip().lower().startswith("es")
    active_client = client or llm_client

    gen_params = inspect.signature(active_client.generate_structured).parameters
    if "image_parts" not in gen_params and not any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in gen_params.values()
    ):
        return FigureAudit(
            checked=False,
            clean=True,
            summary="Visual figure audit skipped (client does not support multimodal image inputs)."
            if is_en
            else "Auditoría visual omitida (el cliente no soporta entradas multimodales).",
        )

    try:
        selected, total_images, skipped = extract_unique_figures(
            pdf_path,
            pages_text,
            parsed_doc=parsed_doc,
            max_figures=max_figures,
        )
    except Exception as exc:
        logger.debug("Figure extraction failed cleanly: %s", exc)
        return FigureAudit(
            checked=False,
            clean=True,
            summary=f"Visual figure audit unavailable ({exc}).",
        )

    if not selected:
        return FigureAudit(
            figures_total_in_pdf=total_images,
            figures_skipped_duplicates_or_icons=skipped,
            figures_inspected=0,
            findings=[],
            clean=True,
            checked=False,
            summary=(
                "No unique substantive raster figures detected for visual audit."
                if is_en
                else "No se detectaron figuras raster únicas sustantivas para auditoría visual."
            ),
        )

    output_lang = "English" if is_en else "Spanish"
    prompt_lines: list[str] = [
        f"OUTPUT LANGUAGE FOR `problem`, `visual_evidence`, `author_question`, and `reasoning_steps`: {output_lang}.",
        f"Inspect the {len(selected)} unique figure(s) attached below in order.",
        "Each attached image corresponds 1-to-1 with the numbered Figure entry below:",
        "",
    ]
    image_parts: list[dict[str, Any]] = []
    valid_pages: set[int] = set()

    for idx, fig in enumerate(selected, start=1):
        valid_pages.add(fig.page)
        prompt_lines.append(
            f"### Image #{idx}: {fig.figure_label} (embedded on PDF p. {fig.page}, {fig.width}x{fig.height}px)\n"
            f"Referencing manuscript text & caption context:\n"
            f"{fig.referencing_context or f'[p. {fig.page}] (no text caption found)'}\n"
        )
        image_parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{fig.png_b64}"},
            }
        )

    user_prompt = "\n".join(prompt_lines)
    try:
        raw_out = await active_client.generate_structured(
            system_prompt=PROMPT_AUDIT_FIGURES,
            user_prompt=user_prompt,
            response_model=_FigureAuditLLMOutput,
            use_strong_model=True,
            image_parts=image_parts,
        )
    except Exception as exc:
        logger.warning("Multimodal figure audit skipped due to LLM error: %s", exc)
        return FigureAudit(
            figures_total_in_pdf=total_images,
            figures_skipped_duplicates_or_icons=skipped,
            figures_inspected=0,
            findings=[],
            clean=True,
            checked=False,
            summary=f"Visual figure audit skipped ({exc}).",
        )

    grounded_findings = _ground_figure_findings(raw_out.findings, pages_text, valid_pages)
    is_clean = len(grounded_findings) == 0
    summary = (
        f"Visual figure audit inspected {len(selected)} unique figure(s): "
        + (
            "no objective visual distortions or text-figure contradictions detected."
            if is_clean
            else f"{len(grounded_findings)} grounded visual inconsistency alert(s) detected."
        )
        if is_en
        else f"Auditoría visual de {len(selected)} figura(s) única(s): "
        + (
            "sin distorsiones visuales ni contradicciones texto-figura detectadas."
            if is_clean
            else f"{len(grounded_findings)} alerta(s) visual(es) verificada(s) detectada(s)."
        )
    )
    return FigureAudit(
        figures_total_in_pdf=total_images,
        figures_skipped_duplicates_or_icons=skipped,
        figures_inspected=len(selected),
        findings=grounded_findings,
        clean=is_clean,
        checked=True,
        summary=summary,
    )
