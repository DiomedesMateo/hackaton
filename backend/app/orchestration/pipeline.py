"""End-to-end async review pipeline executed via FastAPI BackgroundTasks or headless CLI."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.analysis_runner import build_llm_reanalysis_context, run_sandboxed_reanalysis
from app.connectors.arxiv import ArxivConnector, arxiv_connector, normalize_arxiv_identifier
from app.connectors.openalex import OpenAlexConnector, openalex_connector
from app.data_profiler import build_llm_datasets_context, profile_datasets
from app.domain.enums import ClaimType, DriftSeverity, NodeStatus, ReviewStatus, SourceRole, Verdict
from app.domain.schemas import (
    EvidenceVerdict,
    ExtractedClaim,
    PaperMetadata,
    PaywallBlockedError,
    ReviewResult,
    SciTraceError,
    TokenUsageSummary,
    TraceEvent,
    TraceGraph,
)
from app.effect_size import build_llm_effect_size_context, run_effect_size_audit
from app.extraction.claim_extractor import ClaimExtractor, claim_extractor
from app.figure_auditor import run_figure_audit
from app.forensics import build_llm_forensic_context, run_forensic_audit
from app.grounding import run_grounding_check
from app.ingestion.pdf_parser import (
    PDFParser,
    ParsedDocument,
    infer_document_year,
    pdf_parser,
    strip_boilerplate_from_text,
)
from app.ingestion.supplement_analyzer import analyze_supplements
from app.llm.client import usage_tracking_scope
from app.orchestration.event_bus import EventBus, event_bus
from app.reporting.dossier_builder import build_review_dossier, red_team_review_result
from app.retraction_check import build_llm_retraction_context, run_retraction_audit
from app.stats_check import build_llm_stats_context, run_statistical_audit
from app.storage.database import Database, db, normalize_doi
from app.table_text_check import build_llm_table_text_context, run_table_text_audit
from app.tracing.graph_builder import GraphBuilder
from app.tracing.tracer import CitationTracer, ClaimTrace, citation_tracer
from app.verification.verifier import (
    EvidenceVerifier,
    compute_overall_fidelity_score,
    evidence_verifier,
)

logger = logging.getLogger(__name__)


async def _resolve_root_input(
    *,
    review_id: str,
    pdf_path: Optional[Path],
    doi: Optional[str],
    arxiv_id: Optional[str],
    parser: PDFParser,
    openalex: OpenAlexConnector,
    arxiv: ArxivConnector,
) -> tuple[PaperMetadata, ParsedDocument, Path]:
    """Resolve and parse the root scientific article from uploaded PDF, arXiv ID, or DOI."""
    resolved_pdf: Optional[Path] = Path(pdf_path) if pdf_path is not None else None
    metadata: Optional[PaperMetadata] = None

    if arxiv_id:
        canonical_arxiv = normalize_arxiv_identifier(arxiv_id)
        metadata = await arxiv.get_metadata(canonical_arxiv)
        if resolved_pdf is None:
            resolved_pdf = await arxiv.download_pdf(canonical_arxiv)
        if resolved_pdf is None:
            raise SciTraceError(f"Could not download arXiv PDF for '{canonical_arxiv}'.")

    elif doi:
        norm_doi = normalize_doi(doi)
        if not norm_doi:
            raise SciTraceError("Invalid DOI provided.")
        metadata = await openalex.get_by_doi(norm_doi)
        if metadata is None:
            raise SciTraceError(f"No OpenAlex metadata found for DOI '{norm_doi}'.")
        if resolved_pdf is None:
            resolved_pdf = await openalex.download_oa_pdf(metadata)
        if resolved_pdf is None:
            raise PaywallBlockedError(
                f"Root paper '{metadata.title}' ({norm_doi}) is behind a paywall "
                "with no downloadable open-access PDF. Upload the PDF manually to audit it.",
                paper_id=metadata.paper_id,
                doi=norm_doi,
                url=metadata.pdf_url,
            )

    if resolved_pdf is None or not resolved_pdf.is_file():
        raise SciTraceError("Provide a valid PDF file, DOI, or arXiv ID.")

    try:
        parsed_doc = await asyncio.wait_for(
            asyncio.to_thread(parser.parse, resolved_pdf),
            timeout=90.0,
        )
    except asyncio.TimeoutError as exc:
        raise SciTraceError("Timed out (>90s) extracting text and structure from PDF.") from exc

    clean_abstract = (
        strip_boilerplate_from_text(parsed_doc.sections["Abstract"], parsed_doc.blocks)
        if parsed_doc.sections.get("Abstract")
        else None
    )
    if metadata is None:
        inferred_year = infer_document_year(parsed_doc)
        metadata = PaperMetadata(
            paper_id=f"root_{review_id}",
            title=parsed_doc.title,
            authors=list(parsed_doc.authors),
            year=inferred_year,
            doi=normalize_doi(doi),
            arxiv_id=normalize_arxiv_identifier(arxiv_id) if arxiv_id else None,
            abstract=clean_abstract,
            is_retracted=False,
            source_role=SourceRole.UNKNOWN,
        )
    else:
        if not metadata.title or metadata.title == "Untitled":
            metadata.title = parsed_doc.title
        if not metadata.authors and parsed_doc.authors:
            metadata.authors = list(parsed_doc.authors)
        if metadata.year is None:
            metadata.year = infer_document_year(parsed_doc)
        if not metadata.abstract and clean_abstract:
            metadata.abstract = clean_abstract

    return metadata, parsed_doc, resolved_pdf


async def run_review_pipeline(
    review_id: str,
    pdf_path: Optional[Path] = None,
    doi: Optional[str] = None,
    arxiv_id: Optional[str] = None,
    *,
    supplement_paths: Optional[list[Path]] = None,
    supplementary_pdf_paths: Optional[list[Path]] = None,
    sandbox_data_paths: Optional[list[Path]] = None,
    execute_code: bool = True,
    language: str = "en",
    database: Optional[Database] = None,
    bus: Optional[EventBus] = None,
    parser: Optional[PDFParser] = None,
    openalex: Optional[OpenAlexConnector] = None,
    arxiv: Optional[ArxivConnector] = None,
    extractor: Optional[ClaimExtractor] = None,
    tracer: Optional[CitationTracer] = None,
    verifier: Optional[EvidenceVerifier] = None,
) -> ReviewResult:
    """Execute the full scientific audit pipeline and stream live TraceEvents via EventBus."""
    active_db = database or db
    active_bus = bus or event_bus
    active_parser = parser or pdf_parser
    active_openalex = openalex or openalex_connector
    active_arxiv = arxiv or arxiv_connector
    active_extractor = extractor or claim_extractor
    active_tracer = tracer or citation_tracer
    active_verifier = verifier or evidence_verifier

    active_bus.reset(review_id)
    created_at = datetime.now(timezone.utc)
    pipeline_start = time.perf_counter()

    async def emit(
        stage: ReviewStatus,
        message: str,
        progress: int,
        payload: Optional[dict] = None,
    ) -> None:
        await active_bus.publish(
            TraceEvent(
                review_id=review_id,
                stage=stage,
                message=message,
                progress=progress,
                payload=payload or {},
            )
        )

    def _build_usage_summary(tracker) -> TokenUsageSummary:
        return TokenUsageSummary(
            prompt_tokens=tracker.prompt_tokens,
            completion_tokens=tracker.completion_tokens,
            total_tokens=tracker.total_tokens,
            llm_calls=tracker.llm_calls,
            estimated_cost_usd=(tracker.estimated_cost_usd if tracker.has_known_pricing else None),
            models_used=list(tracker.models_used),
            elapsed_seconds=round(time.perf_counter() - pipeline_start, 2),
        )

    with usage_tracking_scope() as usage_tracker:
        try:
            existing = await active_db.get_review(review_id)
            if existing is None:
                await active_db.create_review(
                    review_id,
                    pdf_path=str(pdf_path) if pdf_path else None,
                    status=ReviewStatus.PARSING,
                )
            else:
                created_at = existing.created_at

            await active_db.update_review_status(review_id, ReviewStatus.PARSING)
            await emit(ReviewStatus.PARSING, "Extracting structured PDF text and tables...", 12)

            root_paper, parsed_doc, resolved_pdf = await _resolve_root_input(
                review_id=review_id,
                pdf_path=pdf_path,
                doi=doi,
                arxiv_id=arxiv_id,
                parser=active_parser,
                openalex=active_openalex,
                arxiv=active_arxiv,
            )
            await active_db.upsert_paper(root_paper)
            await active_db.update_review_status(
                review_id,
                ReviewStatus.PARSING,
                title=root_paper.title,
                root_paper=root_paper,
                pdf_path=str(resolved_pdf),
            )
            await emit(
                ReviewStatus.PARSING,
                f"PDF parsed: '{root_paper.title}' ({parsed_doc.page_count} pages, {len(parsed_doc.references)} refs).",
                20,
                {
                    "title": root_paper.title,
                    "page_count": parsed_doc.page_count,
                    "references_count": len(parsed_doc.references),
                    "is_scanned": parsed_doc.is_scanned,
                },
            )

            if parsed_doc.is_scanned and len(parsed_doc.full_text.strip()) < 20:
                await emit(
                    ReviewStatus.PARSING,
                    "WARNING: Image-only scanned PDF detected without selectable text (OCR required). Generating honest 'Cannot be assessed' dossier...",
                    25,
                    {"is_scanned": True, "avg_chars_per_page": parsed_doc.avg_chars_per_page},
                )

                async def _scan_forensics():
                    try:
                        return await asyncio.wait_for(
                            asyncio.to_thread(run_forensic_audit, resolved_pdf, supplement_paths, language=language),
                            timeout=75.0,
                        )
                    except Exception:
                        return None

                async def _scan_datasets():
                    try:
                        return await asyncio.wait_for(
                            asyncio.to_thread(profile_datasets, supplement_paths, language=language),
                            timeout=30.0,
                        )
                    except Exception:
                        return []

                async def _scan_reanalysis():
                    try:
                        return await asyncio.wait_for(
                            asyncio.to_thread(
                                run_sandboxed_reanalysis,
                                supplement_paths,
                                supplementary_pdf_paths=supplementary_pdf_paths,
                                extra_data_paths=sandbox_data_paths,
                                execute_code=execute_code,
                            ),
                            timeout=75.0,
                        )
                    except Exception:
                        return None

                forensic_audit, dataset_profiles, reanalysis_audit = await asyncio.gather(
                    _scan_forensics(),
                    _scan_datasets(),
                    _scan_reanalysis(),
                )
                supplement_artifacts, data_code_check = analyze_supplements(
                    supplement_paths or [],
                    [],
                    language=language,
                    reanalysis_audit=reanalysis_audit,
                    dataset_profiles=dataset_profiles,
                )
                scanned_graph = GraphBuilder()
                scanned_graph.add_node(root_paper, hop=0, status=NodeStatus.RESOLVED)
                result = ReviewResult(
                    review_id=review_id,
                    status=ReviewStatus.COMPLETED,
                    root_paper=root_paper,
                    claims=[],
                    verdicts=[],
                    graph=scanned_graph.build(),
                    overall_fidelity_score=None,
                    forensic_audit=forensic_audit,
                    dataset_profiles=dataset_profiles,
                    reanalysis_audit=reanalysis_audit,
                    supplements=supplement_artifacts,
                    usage=_build_usage_summary(usage_tracker),
                    language=language,
                    created_at=created_at,
                    error=None,
                )
                dossier = build_review_dossier(
                    result,
                    data_and_code_check=data_code_check,
                    language=language,
                )
                is_en_scan = not (language or "en").lower().startswith("es")
                scan_gap = (
                    f"[{root_paper.paper_id}] Image-only scanned PDF without selectable text layer "
                    f"({parsed_doc.page_count} pages, {parsed_doc.avg_chars_per_page} chars/page): "
                    "manuscript claims Cannot be assessed without OCR or the original digital PDF."
                    if is_en_scan
                    else f"[{root_paper.paper_id}] PDF escaneado solo de imágenes sin capa de texto seleccionable "
                    f"({parsed_doc.page_count} páginas, {parsed_doc.avg_chars_per_page} caracteres/pág.): "
                    "los hallazgos no pueden evaluarse (`Cannot be assessed`) sin OCR o el PDF digital original."
                )
                dossier.summary = (
                    f'"{root_paper.title}" could not be text-parsed because the submitted PDF contains scanned images '
                    "without an OCR text layer. Claims are honestly marked as Cannot be assessed instead of guessing."
                    if is_en_scan
                    else f'"{root_paper.title}" no pudo extraerse como texto porque el PDF enviado contiene imágenes '
                    "escaneadas sin capa OCR. Los hallazgos se marcan honestamente como Cannot be assessed sin especular."
                )
                dossier.reporting_gaps.missing_information.insert(0, scan_gap)
                dossier.questions_for_authors.insert(
                    0,
                    "Please provide a searchable digital PDF (or OCR-processed version) so claims and quantitative results can be audited."
                    if is_en_scan
                    else "¿Pueden proporcionar el PDF digital seleccionable (o una versión con OCR) para auditar los hallazgos y cifras?",
                )
                result.dossier = dossier
                await active_db.save_review_result(result, pdf_path=str(resolved_pdf))
                await emit(
                    ReviewStatus.COMPLETED,
                    "Audit completed (scanned PDF without OCR: marked honestly as Cannot be assessed).",
                    100,
                    {"is_scanned": True, "claims_count": 0},
                )
                return result

            if parsed_doc.is_scanned:
                await emit(
                    ReviewStatus.PARSING,
                    "WARNING: Low text density detected (possible partially scanned PDF without OCR).",
                    21,
                    {"is_scanned": True, "avg_chars_per_page": parsed_doc.avg_chars_per_page},
                )

            pages_text: dict[int, str] = dict(parsed_doc.pages_text) if parsed_doc.pages_text else {}
            if not pages_text:
                for blk in parsed_doc.blocks:
                    pnum = blk.bbox.page
                    pages_text[pnum] = f"{pages_text.get(pnum, '')}\n{blk.text}".strip()

            await emit(
                ReviewStatus.PARSING,
                "Running deterministic forensics, stats, table-text, dataset/code re-analysis, and retraction checks in parallel...",
                23,
            )

            async def _task_forensics():
                try:
                    return await asyncio.wait_for(
                        asyncio.to_thread(run_forensic_audit, resolved_pdf, supplement_paths, language=language),
                        timeout=75.0,
                    )
                except Exception:
                    return None

            async def _task_stats():
                try:
                    return await asyncio.wait_for(
                        asyncio.to_thread(run_statistical_audit, pages_text, language=language),
                        timeout=30.0,
                    )
                except Exception:
                    return None

            async def _task_table_text():
                try:
                    return await asyncio.wait_for(
                        asyncio.to_thread(
                            run_table_text_audit,
                            parsed_doc.sections,
                            parsed_doc.tables,
                            pages_text=pages_text,
                            language=language,
                        ),
                        timeout=15.0,
                    )
                except Exception:
                    return None

            async def _task_effect_size():
                try:
                    return await asyncio.wait_for(
                        asyncio.to_thread(
                            run_effect_size_audit,
                            parsed_doc.sections,
                            parsed_doc.tables,
                            parsed_doc.full_text,
                            language=language,
                        ),
                        timeout=15.0,
                    )
                except Exception:
                    return None

            async def _task_datasets():
                try:
                    return await asyncio.wait_for(
                        asyncio.to_thread(profile_datasets, supplement_paths, language=language),
                        timeout=30.0,
                    )
                except Exception:
                    return []

            async def _task_reanalysis():
                try:
                    return await asyncio.wait_for(
                        asyncio.to_thread(
                            run_sandboxed_reanalysis,
                            supplement_paths,
                            supplementary_pdf_paths=supplementary_pdf_paths,
                            extra_data_paths=sandbox_data_paths,
                            execute_code=execute_code,
                        ),
                        timeout=75.0,
                    )
                except Exception:
                    return None

            async def _task_retractions():
                try:
                    doi_source_text = "\n".join(pages_text.values()) if pages_text else parsed_doc.full_text
                    return await asyncio.wait_for(
                        run_retraction_audit(
                            doi_source_text,
                            priority_doi=root_paper.doi,
                            language=language,
                        ),
                        timeout=20.0,
                    )
                except Exception:
                    return None

            (
                forensic_audit,
                statistical_audit,
                table_text_audit,
                effect_size_audit,
                dataset_profiles,
                reanalysis_audit,
                retraction_audit,
            ) = await asyncio.gather(
                _task_forensics(),
                _task_stats(),
                _task_table_text(),
                _task_effect_size(),
                _task_datasets(),
                _task_reanalysis(),
                _task_retractions(),
            )

            if forensic_audit is not None:
                actionable_alerts = [a for a in forensic_audit.alerts if a.severity in ("medium", "high")]
                await emit(
                    ReviewStatus.PARSING,
                    f"FORENSICS: SHA-256 verified · {len(actionable_alerts)} alerts",
                    25,
                    {"sha256": forensic_audit.sha256, "forensic_alerts": len(actionable_alerts)},
                )
            if statistical_audit is not None:
                stat_actionable = [a for a in statistical_audit.alerts if a.severity in ("medium", "high")]
                await emit(
                    ReviewStatus.PARSING,
                    f"STATS: {statistical_audit.checked_count} statistical tests · {len(stat_actionable)} alerts",
                    27,
                    {"stats_checked": statistical_audit.checked_count, "stats_alerts": len(stat_actionable)},
                )
            if dataset_profiles or (reanalysis_audit and (reanalysis_audit.executions or reanalysis_audit.indexed_files)):
                exec_n = len(reanalysis_audit.executions) if reanalysis_audit else 0
                await emit(
                    ReviewStatus.PARSING,
                    f"RE-ANALYSIS: {len(dataset_profiles)} dataset(s) profiled · {exec_n} script(s) evaluated in sandbox",
                    29,
                    {"datasets_count": len(dataset_profiles), "scripts_evaluated": exec_n},
                )
            if retraction_audit is not None:
                await emit(
                    ReviewStatus.PARSING,
                    f"RETRACT: {retraction_audit.checked_dois} DOIs checked · {retraction_audit.retracted_count} retractions",
                    31,
                    {
                        "retract_checked": retraction_audit.checked_dois,
                        "retract_count": retraction_audit.retracted_count,
                        "concern_count": retraction_audit.concern_count,
                    },
                )

            reanalysis_ctx_block = build_llm_reanalysis_context(reanalysis_audit)
            base_deterministic_blocks = [
                blk
                for blk in (
                    build_llm_forensic_context(forensic_audit, language=language),
                    build_llm_stats_context(statistical_audit, language=language),
                    build_llm_table_text_context(table_text_audit, language=language),
                    build_llm_effect_size_context(effect_size_audit, language=language),
                    build_llm_datasets_context(dataset_profiles, language=language),
                    build_llm_retraction_context(retraction_audit, language=language),
                )
                if blk
            ]
            if parsed_doc.is_scanned:
                base_deterministic_blocks.insert(
                    0,
                    "=== PDF EXTRACTION QUALITY WARNING ===\n"
                    f"Low text density detected ({parsed_doc.avg_chars_per_page} chars/page), "
                    "indicating partially scanned pages without OCR. Note this limitation in `reporting_gaps`.",
                )
            deterministic_blocks = list(base_deterministic_blocks)
            if reanalysis_ctx_block:
                deterministic_blocks.append(reanalysis_ctx_block)
            forensic_llm_context = "\n\n".join(deterministic_blocks) if deterministic_blocks else None
            cited_claim_forensic_context = (
                "\n\n".join(base_deterministic_blocks) if base_deterministic_blocks else None
            )

            await active_db.update_review_status(review_id, ReviewStatus.EXTRACTING)
            await emit(
                ReviewStatus.EXTRACTING,
                "Extracting verifiable scientific claims and quantitative metrics...",
                35,
            )
            extract_params = inspect.signature(active_extractor.extract).parameters
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in extract_params.values())
            extract_kwargs: dict[str, object] = {}
            if "forensic_context" in extract_params or has_var_kw:
                extract_kwargs["forensic_context"] = forensic_llm_context
            if "language" in extract_params or has_var_kw:
                extract_kwargs["language"] = language

            extraction_error: Optional[str] = None
            try:
                claims = await active_extractor.extract(parsed_doc, **extract_kwargs)
            except Exception as exc:
                extraction_error = str(exc) or exc.__class__.__name__
                logger.warning("LLM claim extraction failed (%s); degrading to deterministic-only review.", extraction_error)
                claims = []

            await emit(
                ReviewStatus.EXTRACTING,
                (
                    f"Extracted {len(claims)} priority claims for audit."
                    if extraction_error is None
                    else f"LLM extraction unavailable ({extraction_error[:100]}); continuing with deterministic review."
                ),
                40,
                {"claims_count": len(claims)},
            )

            await active_db.update_review_status(review_id, ReviewStatus.TRACING)
            await emit(
                ReviewStatus.TRACING,
                "Starting concurrent multi-hop trace to primary evidence...",
                45,
            )

            graph_builder = GraphBuilder()
            graph_builder.add_node(
                root_paper,
                hop=0,
                status=NodeStatus.RETRACTED if root_paper.is_retracted else NodeStatus.RESOLVED,
            )

            traces_by_claim: dict[str, ClaimTrace] = {}
            total_claims = max(len(claims), 1)
            trace_sem = asyncio.Semaphore(4)
            traced_done = 0

            trace_params = inspect.signature(active_tracer.trace_claim).parameters
            trace_has_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in trace_params.values())
            trace_lang_kw: dict[str, object] = (
                {"language": language} if ("language" in trace_params or trace_has_kw) else {}
            )

            async def _trace_one(claim: ExtractedClaim) -> tuple[str, ClaimTrace]:
                nonlocal traced_done
                async with trace_sem:
                    traced_done += 1
                    step_progress = 45 + int((traced_done / total_claims) * 25)
                    tr = await active_tracer.trace_claim(
                        claim=claim,
                        root_paper=root_paper,
                        root_doc=parsed_doc,
                        graph_builder=graph_builder,
                        review_id=review_id,
                        progress=min(step_progress, 70),
                        **trace_lang_kw,
                    )
                    return claim.claim_id, tr

            if claims:
                trace_pairs = await asyncio.gather(*(_trace_one(c) for c in claims))
                traces_by_claim = dict(trace_pairs)

            await emit(
                ReviewStatus.TRACING,
                f"Citation tracing completed for {len(claims)} claims.",
                70,
                {"traced_claims": len(traces_by_claim)},
            )

            external_texts: dict[str, str] = {}
            for tr in traces_by_claim.values():
                for hop in tr.hops:
                    if hop.hop >= 1:
                        pid = hop.paper.paper_id
                        pieces = [
                            p
                            for p in (
                                external_texts.get(pid),
                                hop.passage_text,
                                hop.statement_in_paper,
                                hop.paper.abstract,
                            )
                            if p
                        ]
                        if pieces:
                            external_texts[pid] = "\n".join(pieces)

            await active_db.update_review_status(review_id, ReviewStatus.VERIFYING)
            await emit(
                ReviewStatus.VERIFYING,
                "Verifying claims against primary evidence, recomputed data, and code outputs...",
                75,
            )

            semaphore = asyncio.Semaphore(4)
            completed_verifications = 0

            async def _verify_single_claim(claim: ExtractedClaim) -> EvidenceVerdict:
                nonlocal completed_verifications
                trace = traces_by_claim[claim.claim_id]
                async with semaphore:
                    try:
                        verify_params = inspect.signature(active_verifier.verify).parameters
                        v_has_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in verify_params.values())
                        verify_kwargs: dict[str, object] = {}
                        if "forensic_context" in verify_params or v_has_kw:
                            verify_kwargs["forensic_context"] = (
                                cited_claim_forensic_context
                                if claim.claim_type == ClaimType.CITED_CLAIM
                                else forensic_llm_context
                            )
                        if "language" in verify_params or v_has_kw:
                            verify_kwargs["language"] = language
                        verdict = await active_verifier.verify(
                            claim=claim,
                            root_paper=root_paper,
                            trace=trace,
                            **verify_kwargs,
                        )
                    except Exception as exc:
                        error_reason = str(exc) or exc.__class__.__name__
                        primary_id = trace.primary_hop.paper.paper_id if trace.primary_hop else None
                        verdict = EvidenceVerdict(
                            claim_id=claim.claim_id,
                            verdict=Verdict.UNVERIFIABLE,
                            confidence=0.0,
                            drift_severity=DriftSeverity.NONE,
                            summary=(
                                "Could not verify this claim due to a transient error "
                                f"({error_reason})."
                            ),
                            methodology_strength="Unavailable (verification error)",
                            source_quote=None,
                            primary_paper_id=primary_id,
                            drift_timeline=[],
                            warnings=[*trace.warnings, f"Isolated verification error: {error_reason}"],
                        )

                if verdict.primary_paper_id:
                    graph_builder.update_node_verdict(verdict.primary_paper_id, verdict.verdict)
                graph_builder.apply_verdict_to_claim_edges(claim.claim_id, verdict.verdict)

                completed_verifications += 1
                verify_progress = 75 + int((completed_verifications / total_claims) * 15)
                await emit(
                    ReviewStatus.VERIFYING,
                    f"[{claim.claim_id}] Verdict: {verdict.verdict.value} (drift: {verdict.drift_severity.value})",
                    min(verify_progress, 90),
                    {
                        "claim_id": claim.claim_id,
                        "verdict": verdict.verdict.value,
                        "drift_severity": verdict.drift_severity.value,
                    },
                )
                return verdict

            async def _run_vision_figures():
                if (os.getenv("SCITRACE_ENABLE_VISION_FIGURES") or "").strip().lower() not in {"1", "true", "yes"}:
                    return None
                try:
                    return await asyncio.wait_for(
                        run_figure_audit(
                            resolved_pdf,
                            pages_text,
                            parsed_doc=parsed_doc,
                            client=active_verifier.client,
                            language=language,
                        ),
                        timeout=75.0,
                    )
                except Exception:
                    return None

            if claims:
                verdicts_tuple, figure_audit = await asyncio.gather(
                    asyncio.gather(*(_verify_single_claim(c) for c in claims)),
                    _run_vision_figures(),
                )
                verdicts = list(verdicts_tuple)
            else:
                verdicts = []
                figure_audit = await _run_vision_figures() if extraction_error is None else None

            if figure_audit is not None and figure_audit.checked:
                await emit(
                    ReviewStatus.VERIFYING,
                    f"VISION: {figure_audit.figures_inspected} unique figure(s) inspected · {len(figure_audit.findings)} alert(s)",
                    91,
                    {
                        "figures_inspected": figure_audit.figures_inspected,
                        "figure_alerts": len(figure_audit.findings),
                    },
                )

            trace_graph = graph_builder.build()
            supplement_artifacts, data_code_check = analyze_supplements(
                supplement_paths or [],
                claims,
                language=language,
                reanalysis_audit=reanalysis_audit,
                dataset_profiles=dataset_profiles,
            )
            fig_findings = (
                figure_audit.findings
                if (figure_audit is not None and figure_audit.findings)
                else []
            )
            fidelity_score = (
                compute_overall_fidelity_score(
                    verdicts,
                    root_paper_id=root_paper.paper_id,
                    figure_findings=fig_findings,
                    has_supplements=bool(supplement_artifacts),
                )
                if (verdicts or fig_findings)
                else None
            )

            result = ReviewResult(
                review_id=review_id,
                status=ReviewStatus.COMPLETED,
                root_paper=root_paper,
                claims=claims,
                verdicts=verdicts,
                graph=trace_graph,
                overall_fidelity_score=fidelity_score,
                forensic_audit=forensic_audit,
                statistical_audit=statistical_audit,
                table_text_audit=table_text_audit,
                effect_size_audit=effect_size_audit,
                figure_audit=figure_audit,
                dataset_profiles=dataset_profiles,
                reanalysis_audit=reanalysis_audit,
                retraction_audit=retraction_audit,
                supplements=supplement_artifacts,
                language=language,
                created_at=created_at,
                error=None,
            )
            result.dossier = build_review_dossier(
                result,
                data_and_code_check=data_code_check,
                language=language,
            )
            if extraction_error is not None and result.dossier is not None:
                result.dossier.reporting_gaps.missing_information.insert(
                    0,
                    f"[{root_paper.paper_id}] Semantic LLM claim extraction was unavailable "
                    f"({extraction_error}); semantic claims Cannot be assessed, while deterministic "
                    "forensic, statistical, table-text, dataset, code, and retraction checks completed.",
                )

            if claims or (extraction_error is None and parsed_doc.full_text.strip()):
                result = await red_team_review_result(
                    result,
                    parsed_doc=parsed_doc,
                    client=active_verifier.client,
                    language=language,
                )

            try:
                supp_line_counts = {
                    s.filename: s.line_count for s in supplement_artifacts if s.line_count > 0
                }
                grounding_audit = await asyncio.wait_for(
                    asyncio.to_thread(
                        run_grounding_check,
                        result,
                        pages_text,
                        supp_line_counts,
                        parsed_doc=parsed_doc,
                        external_texts=external_texts,
                        language=language,
                    ),
                    timeout=30.0,
                )
                result.grounding_audit = grounding_audit
                verified_total = grounding_audit.verified_count + grounding_audit.autocorrected_count
                await emit(
                    ReviewStatus.VERIFYING,
                    f"GROUNDING: {verified_total}/{grounding_audit.checked_references} references verified in document",
                    96,
                    {
                        "grounding_checked": grounding_audit.checked_references,
                        "grounding_verified": grounding_audit.verified_count,
                        "grounding_autocorrected": grounding_audit.autocorrected_count,
                        "grounding_unverified": grounding_audit.unverified_count,
                    },
                )
            except Exception:
                pass

            result.usage = _build_usage_summary(usage_tracker)
            await active_db.save_review_result(result, pdf_path=str(resolved_pdf))
            final_fidelity_score = (
                result.overall_fidelity_score
                if result.overall_fidelity_score is not None
                else fidelity_score
            )
            await emit(
                ReviewStatus.COMPLETED,
                f"Audit completed. Scientific fidelity score: {final_fidelity_score if final_fidelity_score is not None else 'N/A'}/100.",
                100,
                {
                    "overall_fidelity_score": final_fidelity_score,
                    "claims_count": len(claims),
                    "nodes_count": len(trace_graph.nodes),
                    "edges_count": len(trace_graph.edges),
                    "elapsed_seconds": result.usage.elapsed_seconds,
                    "total_tokens": result.usage.total_tokens,
                    "estimated_cost_usd": result.usage.estimated_cost_usd,
                },
            )
            return result

        except (Exception, asyncio.TimeoutError) as exc:
            if isinstance(exc, asyncio.TimeoutError):
                error_msg = "Timeout exceeded while processing the document."
            else:
                error_msg = str(exc) or exc.__class__.__name__
            await active_db.update_review_status(
                review_id,
                ReviewStatus.FAILED,
                error=error_msg,
            )
            await emit(
                ReviewStatus.FAILED,
                f"Error during audit: {error_msg}",
                0,
                {"error": error_msg},
            )
            return ReviewResult(
                review_id=review_id,
                status=ReviewStatus.FAILED,
                root_paper=None,
                claims=[],
                verdicts=[],
                graph=TraceGraph(),
                overall_fidelity_score=None,
                usage=_build_usage_summary(usage_tracker),
                created_at=created_at,
                error=error_msg,
            )
        finally:
            await active_bus.close(review_id)
