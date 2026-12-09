"""Single-pass structured LLM claim extractor with exact PDF BoundingBox alignment."""

from __future__ import annotations

import asyncio
import logging
import math
import re
from typing import Optional

from pydantic import BaseModel, Field

from app.config import settings
from app.domain.enums import ClaimType
from app.domain.schemas import BoundingBox, ExtractedClaim, QuantitativeMetrics, TextSpan
from app.ingestion.pdf_parser import (
    ParsedDocument,
    deduplicate_boilerplate_blocks,
    locate_quote_bbox,
)
from app.llm.client import LLMClient, PROMPT_EXTRACT_CLAIMS, llm_client

logger = logging.getLogger(__name__)

_PRIORITY_SECTIONS: tuple[str, ...] = (
    "Abstract",
    "Results",
    "Discussion",
    "Conclusion",
    "Introduction",
    "Background",
    "Methods",
)
_EXCLUDED_SECTIONS = frozenset({"References", "Acknowledgments", "Appendix"})


class _RawExtractedClaim(BaseModel):
    """Single claim schema returned directly by the LLM."""

    text: str = Field(..., min_length=5, description="Afirmación científica atómica y verificable")
    claim_type: ClaimType
    quote: str = Field(
        ...,
        min_length=5,
        description=(
            "Cita textual LITERAL copiada palabra por palabra en el IDIOMA ORIGINAL del PDF "
            "(NUNCA traducir ni parafrasear; si el artículo está en inglés, DEBE permanecer en inglés exacto)"
        ),
    )
    section: Optional[str] = Field(default=None, description="Sección donde aparece la cita")
    cited_ref_labels: list[str] = Field(
        default_factory=list,
        description='Marcas de cita inline exactas, p. ej. ["[12]"] o ["Vaswani et al., 2017"]',
    )
    metrics: Optional[QuantitativeMetrics] = None


class ClaimExtractionResponse(BaseModel):
    """Reasoning-first structured output returned by the single-pass claim extraction call."""

    reasoning_steps: list[str] = Field(
        default_factory=list,
        description=(
            "OBLIGATORIO COMPLETAR PRIMERO: pasos de razonamiento escéptico revisando "
            "aritmética, consistencia de n, contradicciones Abstract vs. Tablas/Métodos y alertas forenses."
        ),
    )
    critical_audit_notes: str = Field(
        default="",
        description=(
            "Notas críticas previas a la extracción: señala cualquier posible absurdo numérico, "
            "contradicción Abstract vs. Métodos/Tablas, falta de grupo control o spin detectado."
        ),
    )
    claims: list[_RawExtractedClaim] = Field(default_factory=list)


class _RepairedQuoteItem(BaseModel):
    """Repaired verbatim original-language quote anchored to a concrete PDF block."""

    claim_id: str
    block_id: Optional[str] = Field(
        default=None,
        description="ID exacto del bloque (ej. 'p2_b4') donde aparece el pasaje, o null si no existe en el PDF.",
    )
    verbatim_quote: Optional[str] = Field(
        default=None,
        description="Subcadena LITERAL copiada exactamente en el idioma original del bloque (sin traducir).",
    )


class _QuoteRepairResponse(BaseModel):
    """Structured response mapping unlocated/translated quotes back to verbatim PDF passages."""

    repairs: list[_RepairedQuoteItem] = Field(default_factory=list)


def _truncate_text(text: str, limit: int) -> str:
    """Truncate long section text cleanly on a word/sentence boundary."""
    if len(text) <= limit:
        return text
    snippet = text[:limit].rsplit(" ", 1)[0].rstrip()
    return f"{snippet} [...]"


def _build_page_tagged_sections(doc: ParsedDocument) -> dict[str, str]:
    """Return deduplicated section texts annotated with `[p. N]` markers when block page info is available."""
    if not doc.blocks:
        return dict(doc.sections)
    clean_blocks, _removed_bp = deduplicate_boilerplate_blocks(doc.blocks)
    by_sec: dict[str, list[str]] = {}
    last_page_by_sec: dict[str, int] = {}
    for blk in clean_blocks:
        sec = blk.section
        pg = blk.bbox.page
        if last_page_by_sec.get(sec) != pg:
            by_sec.setdefault(sec, []).append(f"[p. {pg}] {blk.text}")
            last_page_by_sec[sec] = pg
        else:
            by_sec.setdefault(sec, []).append(blk.text)
    merged = {sec: "\n\n".join(parts) for sec, parts in by_sec.items()}
    for sec, txt in doc.sections.items():
        if sec not in merged and txt.strip():
            merged[sec] = txt
    return merged


def build_extraction_context(
    doc: ParsedDocument,
    *,
    max_chars: int = 32000,
    max_tables: int = 6,
) -> str:
    """Build a compact, page-tagged, high-signal LLM context from priority sections and extracted tables."""
    parts: list[str] = [f"PAPER TITLE: {doc.title}"]
    remaining = max_chars - len(parts[0]) - 200
    tagged_sections = _build_page_tagged_sections(doc)

    table_budget = min(4500, max_chars // 6) if doc.tables else 0
    section_budget = max(4000, remaining - table_budget)

    ordered_sections: list[tuple[str, str]] = []
    seen_sections: set[str] = set()

    for sec_name in _PRIORITY_SECTIONS:
        if sec_name in tagged_sections and tagged_sections[sec_name].strip():
            ordered_sections.append((sec_name, tagged_sections[sec_name].strip()))
            seen_sections.add(sec_name)

    for sec_name, sec_text in tagged_sections.items():
        if sec_name in seen_sections or sec_name in _EXCLUDED_SECTIONS:
            continue
        if sec_text.strip():
            ordered_sections.append((sec_name, sec_text.strip()))

    if not ordered_sections and doc.full_text.strip():
        ordered_sections.append(("Body", doc.full_text.strip()))

    per_section_cap = max(3000, section_budget // max(min(len(ordered_sections), 5), 1))
    used_section_chars = 0

    for sec_name, sec_text in ordered_sections:
        if used_section_chars >= section_budget:
            break
        allowed = min(per_section_cap, section_budget - used_section_chars)
        if allowed < 300:
            break
        chunk = _truncate_text(sec_text, allowed)
        parts.append(f"\n### SECTION: {sec_name}\n{chunk}")
        used_section_chars += len(chunk)

    if doc.tables and table_budget > 300:
        table_lines: list[str] = ["\n### EXTRACTED TABLES"]
        used_table_chars = 0
        for idx, table in enumerate(doc.tables[:max_tables], start=1):
            table_snippet = _truncate_text(table.markdown, max(500, table_budget // max_tables))
            if used_table_chars + len(table_snippet) > table_budget:
                break
            table_lines.append(f"\n[Tabla {idx} - Página {table.page}]\n{table_snippet}")
            used_table_chars += len(table_snippet)
        if len(table_lines) > 1:
            parts.append("\n".join(table_lines))

    if doc.references:
        sample_labels = ", ".join(ref.label for ref in doc.references[:12])
        parts.append(f"\n### DETECTED REFERENCE STYLE ({len(doc.references)} refs)\nExamples: {sample_labels}")

    return "\n".join(parts)


def _split_long_section(sec_name: str, sec_text: str, max_piece_chars: int) -> list[tuple[str, str]]:
    """Split an oversized section into clean paragraph/word pieces with no mid-word cuts."""
    if len(sec_text) <= max_piece_chars:
        return [(sec_name, sec_text)]

    pieces: list[tuple[str, str]] = []
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", sec_text) if p.strip()]
    buf: list[str] = []
    buf_len = 0
    part_idx = 1

    def _flush() -> None:
        nonlocal buf, buf_len, part_idx
        if not buf:
            return
        label = f"{sec_name} (parte {part_idx})"
        pieces.append((label, "\n\n".join(buf)))
        part_idx += 1
        buf = []
        buf_len = 0

    for para in paragraphs:
        if len(para) > max_piece_chars:
            _flush()
            cursor = 0
            while cursor < len(para):
                end = min(len(para), cursor + max_piece_chars)
                if end < len(para):
                    space_idx = para.rfind(" ", cursor, end)
                    if space_idx > cursor + max_piece_chars // 2:
                        end = space_idx
                chunk_text = para[cursor:end].strip()
                if chunk_text:
                    pieces.append((f"{sec_name} (parte {part_idx})", chunk_text))
                    part_idx += 1
                cursor = end
            continue

        if buf_len + len(para) + 2 > max_piece_chars:
            _flush()
        buf.append(para)
        buf_len += len(para) + 2

    _flush()
    return pieces


def build_extraction_chunks(
    doc: ParsedDocument,
    *,
    max_chars: int = 32000,
    max_chunks: int = 3,
    max_tables: int = 8,
) -> list[str]:
    """Build 1 context for normal papers or up to `max_chunks` page-tagged windows for long manuscripts."""
    tagged_sections = _build_page_tagged_sections(doc)
    ordered_sections: list[tuple[str, str]] = []
    seen_sections: set[str] = set()

    for sec_name in _PRIORITY_SECTIONS:
        if sec_name in tagged_sections and tagged_sections[sec_name].strip():
            ordered_sections.append((sec_name, tagged_sections[sec_name].strip()))
            seen_sections.add(sec_name)

    for sec_name, sec_text in tagged_sections.items():
        if sec_name in seen_sections or sec_name in _EXCLUDED_SECTIONS:
            continue
        if sec_text.strip():
            ordered_sections.append((sec_name, sec_text.strip()))

    if not ordered_sections and doc.full_text.strip():
        ordered_sections.append(("Body", doc.full_text.strip()))

    total_chars = sum(len(txt) for _, txt in ordered_sections)
    if total_chars <= max_chars and len(doc.tables) <= 6:
        return [build_extraction_context(doc, max_chars=max_chars, max_tables=6)]

    header_parts = [f"TÍTULO DEL ARTÍCULO: {doc.title}"]
    abstract_text = (doc.sections.get("Abstract") or "").strip()
    if abstract_text:
        header_parts.append(f"\n### RESUMEN (ANCLA GLOBAL)\n{_truncate_text(abstract_text, 1500)}")
    if doc.references:
        sample_labels = ", ".join(ref.label for ref in doc.references[:12])
        header_parts.append(
            f"\n### ESTILO DE REFERENCIAS DETECTADO ({len(doc.references)} refs)\nEjemplos: {sample_labels}"
        )
    shared_header = "\n".join(header_parts)

    body_sections = [
        (name, txt) for name, txt in ordered_sections if not (name == "Abstract" and abstract_text)
    ]
    if not body_sections:
        return [build_extraction_context(doc, max_chars=max_chars, max_tables=4)]

    table_budget_per_chunk = 2800 if doc.tables else 0
    window_text_budget = max(5000, max_chars - len(shared_header) - table_budget_per_chunk - 300)
    piece_cap = max(3000, window_text_budget // 2)

    pieces: list[tuple[str, str]] = []
    for sec_name, sec_text in body_sections:
        pieces.extend(_split_long_section(sec_name, sec_text, piece_cap))

    packed_windows: list[list[tuple[str, str]]] = []
    current_win: list[tuple[str, str]] = []
    current_len = 0

    for label, txt in pieces:
        if current_win and current_len + len(txt) + 40 > window_text_budget:
            packed_windows.append(current_win)
            if len(packed_windows) >= max_chunks:
                current_win = []
                break
            current_win = []
            current_len = 0
        current_win.append((label, txt))
        current_len += len(txt) + 40

    if current_win and len(packed_windows) < max_chunks:
        packed_windows.append(current_win)

    if len(packed_windows) <= 1:
        return [build_extraction_context(doc, max_chars=max_chars, max_tables=min(max_tables, 6))]

    tables_slice = list(doc.tables[:max_tables])
    tables_per_win = max(1, math.ceil(len(tables_slice) / len(packed_windows))) if tables_slice else 0

    chunks: list[str] = []
    total_wins = len(packed_windows)
    for win_idx, win_pieces in enumerate(packed_windows):
        chunk_parts = [
            f"{shared_header}\n\n[VENTANA DE LECTURA {win_idx + 1} DE {total_wins}]"
        ]
        for label, txt in win_pieces:
            chunk_parts.append(f"\n### SECCIÓN: {label}\n{txt}")

        if tables_slice and tables_per_win > 0:
            start_t = win_idx * tables_per_win
            win_tables = tables_slice[start_t : start_t + tables_per_win]
            if win_tables:
                t_lines = ["\n### TABLAS EXTRAÍDAS (VENTANA)"]
                per_table_cap = max(500, table_budget_per_chunk // max(len(win_tables), 1))
                for offset, tbl in enumerate(win_tables, start=start_t + 1):
                    t_lines.append(
                        f"\n[Tabla {offset} - Página {tbl.page}]\n{_truncate_text(tbl.markdown, per_table_cap)}"
                    )
                chunk_parts.append("\n".join(t_lines))

        chunks.append("\n".join(chunk_parts))

    return chunks


def _infer_section_for_bbox(doc: ParsedDocument, bbox: Optional[BoundingBox]) -> Optional[str]:
    """Find the section label of the block containing a located (line-level or block-level) BoundingBox."""
    if bbox is None:
        return None
    for blk in doc.blocks:
        if blk.bbox.page != bbox.page:
            continue
        if (
            blk.bbox.y0 - 2.0 <= bbox.y0
            and bbox.y1 <= blk.bbox.y1 + 2.0
            and blk.bbox.x0 - 4.0 <= bbox.x0
            and bbox.x1 <= blk.bbox.x1 + 4.0
        ):
            return blk.section
    return None


def _has_any_metric(metrics: Optional[QuantitativeMetrics]) -> bool:
    if metrics is None:
        return False
    return any(
        value is not None and str(value).strip() != ""
        for value in (
            metrics.sample_size,
            metrics.p_value,
            metrics.effect_size,
            metrics.confidence_interval,
            metrics.population_or_dataset,
        )
    )


class ClaimExtractor:
    """Extract atomic scientific claims, citations, and quantitative metrics in one LLM pass."""

    def __init__(
        self,
        *,
        client: Optional[LLMClient] = None,
        max_claims: Optional[int] = None,
    ) -> None:
        self.client = client or llm_client
        self.max_claims = max_claims if max_claims is not None else settings.max_claims

    async def extract(
        self,
        doc: ParsedDocument,
        *,
        max_claims: Optional[int] = None,
        use_strong_model: bool = True,
        forensic_context: Optional[str] = None,
        language: str = "en",
    ) -> list[ExtractedClaim]:
        """Extract priority claims from a ParsedDocument (single-pass or chunked) with PDF coordinates."""
        limit = max_claims if max_claims is not None else self.max_claims
        chunks = build_extraction_chunks(doc)
        output_lang = "Spanish" if language.strip().lower().startswith("es") else "English"

        def _build_prompt(chunk_text: str, chunk_limit: int, include_forensics: bool) -> str:
            forensic_block = f"\n\n{forensic_context}\n" if (include_forensics and forensic_context) else ""
            return (
                f"OUTPUT LANGUAGE FOR `text`, `reasoning_steps`, and `critical_audit_notes`: {output_lang}.\n"
                f"Extract up to {chunk_limit} highest-impact verifiable scientific claims from across ALL "
                "substantive sections of the manuscript below (Abstract, Introduction, Background, Methods, "
                "Results, Discussion, Limitations, Conclusions).\n"
                "PRIORITIZE: causal conclusions, methodological/control/randomization claims, statistical "
                "interpretations, comparative multipliers/trends, key cited claims (`CITED_CLAIM`), and "
                "strong factual claims that should be critically audited.\n"
                "DO NOT waste claim slots listing individual raw rows of a table as separate trivial claims; "
                "avoid filler/structural sentences (e.g., 'In section 2 we describe...').\n"
                "STRICT FAITHFULNESS FOR `text`: NEVER soften or neutralize comparatives, multipliers, "
                "quantifiers, or causal verbs when translating (e.g., keep 'doubled', 'several times higher', "
                "'definitively prove', 'all studies', 'caused', 'guarantee randomization').\n"
                "MANDATORY RULE FOR `quote`: ALWAYS copy the literal excerpt IN THE EXACT ORIGINAL LANGUAGE of "
                "the manuscript (if the PDF is in English, `quote` MUST stay in exact English word-for-word; "
                "if in Spanish, exact Spanish — NEVER translate or paraphrase `quote`, or PDF highlighting will fail).\n"
                "CRITICAL RULE FOR NARRATIVE CITATIONS: when a citation is narrative "
                "(e.g., 'Szegedy et al. (2014b)', 'Goodfellow et al. (2014)', 'Muciño y cols. (2020)'), "
                "`cited_ref_labels` MUST include the author surname with the year "
                "(e.g., `[\"Szegedy et al. (2014b)\"]`), NEVER just `[\"(2014b)\"]`."
                f"{forensic_block}\n\n"
                f"{chunk_text}"
            )

        raw_candidates: list[_RawExtractedClaim] = []
        if len(chunks) == 1:
            response = await self.client.generate_structured(
                system_prompt=PROMPT_EXTRACT_CLAIMS,
                user_prompt=_build_prompt(chunks[0], limit, include_forensics=True),
                response_model=ClaimExtractionResponse,
                use_strong_model=use_strong_model,
            )
            raw_candidates.extend(response.claims)
        else:
            per_chunk_limit = max(3, min(limit, math.ceil(limit / len(chunks)) + 2))
            first_error: Optional[Exception] = None

            async def _extract_chunk(idx: int, chunk_text: str) -> tuple[list[_RawExtractedClaim], Optional[Exception]]:
                try:
                    response = await self.client.generate_structured(
                        system_prompt=PROMPT_EXTRACT_CLAIMS,
                        user_prompt=_build_prompt(chunk_text, per_chunk_limit, include_forensics=(idx == 0)),
                        response_model=ClaimExtractionResponse,
                        use_strong_model=use_strong_model,
                    )
                    return response.claims, None
                except Exception as exc:
                    logger.warning("Chunk %d/%d claim extraction failed: %s", idx + 1, len(chunks), exc)
                    return [], exc

            chunk_results = await asyncio.gather(
                *(_extract_chunk(idx, ch) for idx, ch in enumerate(chunks))
            )
            for chunk_claims, err in chunk_results:
                raw_candidates.extend(chunk_claims)
                if err is not None and first_error is None:
                    first_error = err
            if not raw_candidates and first_error is not None:
                raise first_error

        candidates: list[tuple[int, ExtractedClaim]] = []
        seen_quotes: set[str] = set()
        seen_token_sets: list[tuple[set[str], set[str]]] = []

        for order_idx, raw in enumerate(raw_candidates):
            clean_text = raw.text.strip()
            clean_quote = raw.quote.strip()
            if not clean_text or not clean_quote:
                continue

            dedup_key = re.sub(r"\s+", " ", clean_quote.lower())
            if dedup_key in seen_quotes:
                continue
            q_tokens = set(re.findall(r"[a-z0-9áéíóúñü]{4,}|\d+(?:\.\d+)?|[a-z]\d+", dedup_key))
            q_nums = set(re.findall(r"\d+(?:\.\d+)?", dedup_key))
            if len(chunks) > 1 and q_tokens and any(
                prev_nums == q_nums
                and len(q_tokens & prev_toks) / max(len(q_tokens | prev_toks), 1) >= 0.85
                for prev_toks, prev_nums in seen_token_sets
            ):
                continue
            seen_quotes.add(dedup_key)
            if q_tokens:
                seen_token_sets.append((q_tokens, q_nums))

            bbox = locate_quote_bbox(doc, clean_quote)
            section = raw.section or _infer_section_for_bbox(doc, bbox)
            cited_labels = [lbl.strip() for lbl in raw.cited_ref_labels if lbl and lbl.strip()]
            metrics = raw.metrics if _has_any_metric(raw.metrics) else None

            priority_score = (
                (3 if bbox is not None else 0)
                + (2 if metrics is not None else 0)
                + (2 if cited_labels else 0)
                + (1 if raw.claim_type in {ClaimType.OWN_FINDING, ClaimType.CITED_CLAIM} else 0)
            )
            candidates.append(
                (
                    priority_score,
                    ExtractedClaim(
                        claim_id=f"claim_{order_idx + 1}",
                        text=clean_text,
                        claim_type=raw.claim_type,
                        source_span=TextSpan(
                            quote=clean_quote,
                            section=section,
                            bbox=bbox,
                        ),
                        cited_ref_labels=cited_labels,
                        metrics=metrics,
                    ),
                )
            )

        if len(chunks) > 1 and len(candidates) > limit:
            candidates.sort(key=lambda item: item[0], reverse=True)

        extracted: list[ExtractedClaim] = []
        for _score, claim in candidates[:limit]:
            extracted.append(claim.model_copy(update={"claim_id": f"claim_{len(extracted) + 1}"}))

        unlocated = [c for c in extracted if c.source_span.bbox is None]
        if doc.blocks and unlocated:
            extracted = await self._repair_unlocated_quotes(doc, extracted)

        return extracted

    async def _repair_unlocated_quotes(
        self,
        doc: ParsedDocument,
        claims: list[ExtractedClaim],
    ) -> list[ExtractedClaim]:
        """Recover exact verbatim quotes + PDF bboxes when the LLM translated or paraphrased quotes."""
        unlocated = [c for c in claims if c.source_span.bbox is None]
        if not unlocated or not doc.blocks:
            return claims

        block_by_id = {b.block_id: b for b in doc.blocks}
        catalog_lines: list[str] = []
        used_chars = 0
        max_catalog_chars = 18000
        for blk in doc.blocks:
            if blk.section in _EXCLUDED_SECTIONS:
                continue
            snippet = " ".join(blk.text.split())
            if len(snippet) < 15:
                continue
            line = f"[{blk.block_id}] ({blk.section}, p.{blk.bbox.page}): {snippet[:700]}"
            if used_chars + len(line) > max_catalog_chars:
                break
            catalog_lines.append(line)
            used_chars += len(line) + 1

        if not catalog_lines:
            return claims

        claims_block = "\n".join(
            f"- {c.claim_id}: text={c.text!r} | quote_actual={c.source_span.quote!r}"
            for c in unlocated
        )
        repair_system = (
            "You are an exact PDF quote aligner. For each listed claim, find the PDF block "
            "that contains that exact finding and return its exact `block_id` and a `verbatim_quote` "
            "copied WORD-FOR-WORD in the block's original language (NEVER translate or paraphrase). "
            "If a claim does NOT appear in any block, return `block_id: null` and `verbatim_quote: null`."
        )
        repair_user = (
            "CLAIMS WITHOUT PDF COORDINATES:\n"
            f"{claims_block}\n\n"
            "ORIGINAL PDF BLOCKS:\n"
            + "\n".join(catalog_lines)
        )

        try:
            repair_resp = await self.client.generate_structured(
                system_prompt=repair_system,
                user_prompt=repair_user,
                response_model=_QuoteRepairResponse,
                use_strong_model=False,
            )
        except Exception as exc:
            logger.debug("Quote repair pass skipped/failed: %s", exc)
            return claims

        if not isinstance(repair_resp, _QuoteRepairResponse):
            return claims

        repairs_by_id = {r.claim_id: r for r in repair_resp.repairs}
        repaired_claims: list[ExtractedClaim] = []
        for claim in claims:
            if claim.source_span.bbox is not None or claim.claim_id not in repairs_by_id:
                repaired_claims.append(claim)
                continue

            item = repairs_by_id[claim.claim_id]
            new_quote = (item.verbatim_quote or "").strip()
            new_bbox: Optional[BoundingBox] = None
            new_section = claim.source_span.section

            if new_quote:
                new_bbox = locate_quote_bbox(doc, new_quote)
            if new_bbox is None and item.block_id and item.block_id in block_by_id:
                blk = block_by_id[item.block_id]
                if new_quote:
                    from app.ingestion.pdf_parser import _normalize_for_match

                    norm_q = _normalize_for_match(new_quote)
                    norm_b = _normalize_for_match(blk.text)
                    q_toks = {t for t in norm_q.split() if len(t) > 2}
                    b_toks = set(norm_b.split())
                    if norm_q and (norm_q in norm_b or (q_toks and len(q_toks & b_toks) / len(q_toks) >= 0.65)):
                        new_bbox = blk.bbox
                        new_section = new_section or blk.section

            if new_bbox is not None:
                inferred_sec = _infer_section_for_bbox(doc, new_bbox) or new_section
                repaired_claims.append(
                    claim.model_copy(
                        update={
                            "source_span": TextSpan(
                                quote=new_quote or claim.source_span.quote,
                                section=inferred_sec,
                                bbox=new_bbox,
                            )
                        }
                    )
                )
            else:
                repaired_claims.append(claim)

        return repaired_claims


claim_extractor = ClaimExtractor()
