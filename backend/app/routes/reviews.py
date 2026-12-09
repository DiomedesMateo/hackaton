"""REST endpoints for creating, listing, inspecting, serving PDFs, and exporting scientific reviews."""

from __future__ import annotations

import asyncio
import inspect
import io
import json
import os
import shutil
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Body, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app.config import settings
from app.domain.enums import NodeStatus, ReviewStatus, SourceRole, Verdict
from app.domain.schemas import (
    CollectionSummary,
    GraphEdge,
    GraphNode,
    GraphPosition,
    PaperMetadata,
    ReviewResult,
)
from app.ingestion.pdf_parser import infer_document_year, pdf_parser
from app.orchestration.pipeline import run_review_pipeline
from app.reporting.dossier_builder import build_collection_summary, build_review_dossier
from app.reporting.report_builder import build_json_report, build_markdown_report
from app.security_ingest import (
    MAX_BATCH_FILES,
    sanitize_filename,
    validate_pdf_bytes,
    validate_supplement_bytes,
)
from app.storage import database as db_module
from app.storage.document_cache import document_cache
from app.tracing.graph_builder import _VERDICT_TO_RELATION
from app.tracing.passage_locator import passage_locator
from app.tracing.source_classifier import source_classifier
from app.tracing.tracer import ClaimTrace, TraceHop
from app.verification.verifier import compute_overall_fidelity_score, evidence_verifier

router = APIRouter(prefix="/api/reviews", tags=["reviews"])
batches_router = APIRouter(prefix="/api/batches", tags=["batches"])


class CollectionSummaryRequest(BaseModel):
    """Optional filter and language for generating a consolidated collection summary."""

    review_ids: Optional[list[str]] = Field(default=None)
    language: str = Field(default="en")


class ExportZipRequest(BaseModel):
    """Request payload to export a collection bundle as a sanitized .zip archive."""

    review_ids: Optional[list[str]] = Field(default=None)
    language: str = Field(default="en")


class BatchFileProgress(BaseModel):
    """Per-file progress entry within a batch collection audit."""

    filename: str
    status: Literal["pending", "running", "completed", "failed"] = "pending"
    review_id: Optional[str] = None
    error: Optional[str] = None


class BatchStatusResponse(BaseModel):
    """Status snapshot of an asynchronous batch collection audit."""

    batch_id: str
    status: Literal["pending", "running", "completed", "failed"] = "pending"
    language: str = "en"
    total_files: int = 0
    completed_files: int = 0
    failed_files: int = 0
    files: list[BatchFileProgress] = Field(default_factory=list)
    collection_summary: Optional[CollectionSummary] = None
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


_BATCH_STORE: dict[str, BatchStatusResponse] = {}


async def _persist_batch_state(state: BatchStatusResponse) -> None:
    """Best-effort SQLite persistence of batch state so status survives server restarts."""
    try:
        await db_module.db.save_batch_state(
            state.batch_id,
            state.status,
            state.model_dump_json(),
            state.created_at,
        )
    except Exception:
        pass


async def _load_completed_reviews(review_ids: Optional[list[str]] = None) -> list[ReviewResult]:
    reviews: list[ReviewResult] = []
    if review_ids:
        for rid in review_ids:
            rev = await db_module.db.get_review(rid)
            if rev is not None and rev.status == ReviewStatus.COMPLETED:
                reviews.append(rev)
    else:
        summaries = await db_module.db.list_reviews(limit=100)
        for s in summaries:
            if s.get("status") == ReviewStatus.COMPLETED.value:
                rev = await db_module.db.get_review(str(s["review_id"]))
                if rev is not None:
                    reviews.append(rev)
    return reviews


@router.post("/collection-summary", response_model=CollectionSummary)
async def create_collection_summary_endpoint(
    payload: Optional[CollectionSummaryRequest] = Body(default=None),
) -> CollectionSummary:
    """Generate a consolidated review summary across all (or selected) audited papers."""
    req = payload or CollectionSummaryRequest()
    reviews = await _load_completed_reviews(req.review_ids)
    return build_collection_summary(reviews, language=req.language)


@router.post("/export-zip")
async def export_collection_zip_endpoint(
    payload: Optional[ExportZipRequest] = Body(default=None),
) -> StreamingResponse:
    """Export audited papers as a sanitized ZIP bundle with dossiers, summary, and SHA-256 manifest."""
    req = payload or ExportZipRequest()
    lang = "es" if req.language.strip().lower().startswith("es") else "en"
    reviews = await _load_completed_reviews(req.review_ids)

    summary = build_collection_summary(reviews, language=lang)
    buf = io.BytesIO()
    used_dossier_names: set[str] = set()
    manifest_papers: list[dict[str, Any]] = []

    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("collection_summary.md", summary.markdown or "# Collection Summary\n")

        for rev in reviews:
            dossier = rev.dossier or build_review_dossier(rev, language=lang)
            if rev.dossier is None:
                rev = rev.model_copy(update={"dossier": dossier})
            raw_pid = rev.root_paper.paper_id if rev.root_paper else rev.review_id
            safe_pid = sanitize_filename(raw_pid, fallback=rev.review_id)
            candidate = f"dossier_{safe_pid}.md"
            if candidate in used_dossier_names:
                candidate = f"dossier_{safe_pid}_{sanitize_filename(rev.review_id)}.md"
            used_dossier_names.add(candidate)

            arcname = f"dossiers/{candidate}"
            md_content = build_markdown_report(rev)
            zf.writestr(arcname, md_content)

            forensic = rev.forensic_audit
            stats = rev.statistical_audit
            retract = rev.retraction_audit
            manifest_papers.append(
                {
                    "review_id": rev.review_id,
                    "title": rev.root_paper.title if rev.root_paper else rev.review_id,
                    "filename": arcname,
                    "sha256": forensic.sha256 if forensic else "unavailable",
                    "supplementary_hashes": forensic.supplementary_hashes if forensic else {},
                    "recommendation": dossier.recommendation.decision.value,
                    "confidence": {
                        "level": dossier.recommendation.confidence_level.value,
                        "percent": dossier.recommendation.confidence_percent,
                    },
                    "alerts_count": {
                        "forensic": len(forensic.alerts) if forensic else 0,
                        "statistical": len(stats.alerts) if stats else 0,
                        "retracted": retract.retracted_count if retract else 0,
                        "expression_of_concern": retract.concern_count if retract else 0,
                    },
                }
            )

        manifest = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "total_papers": len(reviews),
            "language": lang,
            "papers": manifest_papers,
        }
        zf.writestr("manifest_sha256.json", json.dumps(manifest, indent=2, ensure_ascii=False))

    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="scitrace_collection_bundle.zip"'
        },
    )


async def _run_batch_job(
    batch_id: str,
    jobs: list[tuple[int, str, Path]],
    language: str,
) -> None:
    """Process a batch of validated PDFs with bounded concurrency (2) and build collection_summary."""
    state = _BATCH_STORE.get(batch_id)
    if state is None:
        return
    state.status = "running"
    await _persist_batch_state(state)
    try:
        batch_concurrency = max(1, int(os.getenv("SCITRACE_BATCH_CONCURRENCY", "1")))
    except ValueError:
        batch_concurrency = 1
    sem = asyncio.Semaphore(batch_concurrency)

    async def _process_one(file_idx: int, review_id: str, pdf_path: Path) -> None:
        async with sem:
            state.files[file_idx].status = "running"
            await _persist_batch_state(state)
            try:
                res = await run_review_pipeline(
                    review_id=review_id,
                    pdf_path=pdf_path,
                    language=language,
                )
                if res.status == ReviewStatus.COMPLETED:
                    state.files[file_idx].status = "completed"
                    state.completed_files += 1
                else:
                    state.files[file_idx].status = "failed"
                    state.files[file_idx].error = res.error or "Error durante la auditoría."
                    state.failed_files += 1
            except Exception as exc:
                state.files[file_idx].status = "failed"
                state.files[file_idx].error = str(exc) or exc.__class__.__name__
                state.failed_files += 1
            await _persist_batch_state(state)

    await asyncio.gather(*(_process_one(idx, rid, path) for idx, rid, path in jobs))

    succeeded_ids = [
        f.review_id for f in state.files if f.status == "completed" and f.review_id
    ]
    if succeeded_ids:
        completed_reviews = await _load_completed_reviews(succeeded_ids)
        state.collection_summary = build_collection_summary(completed_reviews, language=language)
        state.status = "completed"
    else:
        state.status = "failed"
    await _persist_batch_state(state)


@router.post("/batch", response_model=BatchStatusResponse)
async def create_batch_review_endpoint(
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
    language: str = Form(default="en"),
) -> BatchStatusResponse:
    """Upload a batch of up to MAX_BATCH_FILES PDFs for concurrent collection auditing."""
    if not files:
        raise HTTPException(status_code=400, detail="Please attach at least one PDF file.")
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(
            status_code=400,
            detail=f"Batch exceeds the maximum limit of {MAX_BATCH_FILES} PDF files.",
        )

    lang = "es" if language.strip().lower().startswith("es") else "en"
    batch_id = f"batch_{uuid.uuid4().hex[:12]}"
    file_entries: list[BatchFileProgress] = []
    valid_jobs: list[tuple[int, str, Path]] = []
    failed_count = 0

    for idx, upload in enumerate(files):
        raw_name = upload.filename or f"paper_{idx + 1}.pdf"
        safe_name = sanitize_filename(raw_name, fallback=f"paper_{idx + 1}.pdf")
        try:
            content = await upload.read()
            safe_name, _pages = validate_pdf_bytes(content, safe_name)
            review_id = f"rev_{uuid.uuid4().hex[:12]}"
            saved_path = document_cache.save_pdf_bytes(f"upload:{review_id}", content)
            await db_module.db.create_review(
                review_id,
                title=Path(safe_name).stem,
                pdf_path=str(saved_path),
                status=ReviewStatus.PENDING,
            )
            file_entries.append(
                BatchFileProgress(
                    filename=safe_name,
                    status="pending",
                    review_id=review_id,
                )
            )
            valid_jobs.append((idx, review_id, saved_path))
        except HTTPException as exc:
            failed_count += 1
            file_entries.append(
                BatchFileProgress(
                    filename=safe_name,
                    status="failed",
                    error=str(exc.detail),
                )
            )
        except Exception as exc:
            failed_count += 1
            file_entries.append(
                BatchFileProgress(
                    filename=safe_name,
                    status="failed",
                    error=str(exc),
                )
            )

    if not valid_jobs:
        raise HTTPException(
            status_code=400,
            detail="None of the uploaded batch files passed PDF security validation.",
        )

    state = BatchStatusResponse(
        batch_id=batch_id,
        status="pending",
        language=lang,
        total_files=len(files),
        completed_files=0,
        failed_files=failed_count,
        files=file_entries,
    )
    _BATCH_STORE[batch_id] = state
    await _persist_batch_state(state)
    background_tasks.add_task(_run_batch_job, batch_id, valid_jobs, lang)
    return state


@batches_router.get("/{batch_id}", response_model=BatchStatusResponse)
async def get_batch_status_endpoint(batch_id: str) -> BatchStatusResponse:
    """Return live progress per file and final collection_summary for a batch audit."""
    state = _BATCH_STORE.get(batch_id)
    if state is None:
        raw = await db_module.db.get_batch_state(batch_id)
        if raw is not None:
            state = BatchStatusResponse.model_validate_json(raw)
            _BATCH_STORE[batch_id] = state
    if state is None:
        raise HTTPException(status_code=404, detail=f"Batch '{batch_id}' not found.")
    return state


@router.post("")
async def create_review_endpoint(
    background_tasks: BackgroundTasks,
    file: Optional[UploadFile] = File(default=None),
    doi: Optional[str] = Form(default=None),
    arxiv_id: Optional[str] = Form(default=None),
    language: str = Form(default="en"),
    supplements: list[UploadFile] = File(default=[]),
) -> dict[str, str]:
    """Create a new audit review from an uploaded PDF, DOI, or arXiv ID (+ optional supplements)."""
    cleaned_doi = doi.strip() if doi and doi.strip() else None
    cleaned_arxiv = arxiv_id.strip() if arxiv_id and arxiv_id.strip() else None
    lang = "es" if language.strip().lower().startswith("es") else "en"

    if file is None and cleaned_doi is None and cleaned_arxiv is None:
        raise HTTPException(
            status_code=400,
            detail="Please upload a PDF file or provide a DOI or arXiv ID.",
        )

    review_id = f"rev_{uuid.uuid4().hex[:12]}"
    saved_pdf_path: Optional[Path] = None
    initial_title: Optional[str] = None

    if file is not None:
        content = await file.read()
        safe_pdf_name, _page_count = validate_pdf_bytes(content, file.filename)
        saved_pdf_path = document_cache.save_pdf_bytes(f"upload:{review_id}", content)
        initial_title = Path(safe_pdf_name).stem or f"Uploaded PDF ({review_id})"
    elif cleaned_arxiv:
        initial_title = f"arXiv:{cleaned_arxiv}"
    elif cleaned_doi:
        initial_title = f"DOI:{cleaned_doi}"

    saved_supplements: list[Path] = []
    if supplements:
        supp_dir = settings.resolved_data_dir / "supplements" / review_id
        supp_dir.mkdir(parents=True, exist_ok=True)
        for sup_file in supplements:
            if not sup_file.filename:
                continue
            sup_bytes = await sup_file.read()
            safe_name = validate_supplement_bytes(sup_bytes, sup_file.filename)
            dest = supp_dir / safe_name
            dest.write_bytes(sup_bytes)
            saved_supplements.append(dest)

    await db_module.db.create_review(
        review_id,
        title=initial_title,
        pdf_path=str(saved_pdf_path) if saved_pdf_path else None,
        status=ReviewStatus.PENDING,
    )

    background_tasks.add_task(
        run_review_pipeline,
        review_id=review_id,
        pdf_path=saved_pdf_path,
        doi=cleaned_doi,
        arxiv_id=cleaned_arxiv,
        supplement_paths=saved_supplements,
        language=lang,
    )

    return {"review_id": review_id, "status": ReviewStatus.PENDING.value}


@router.get("")
async def list_reviews_endpoint(limit: int = Query(default=50, ge=1, le=200)) -> list[dict[str, Any]]:
    """List saved scientific audit reviews ordered by most recent first."""
    return await db_module.db.list_reviews(limit=limit)


@router.get("/{review_id}", response_model=ReviewResult)
async def get_review_endpoint(review_id: str) -> ReviewResult:
    """Return the complete ReviewResult for a given review_id (with lazy 7-section dossier)."""
    review = await db_module.db.get_review(review_id)
    if review is None:
        raise HTTPException(status_code=404, detail=f"Review '{review_id}' not found.")
    if review.status == ReviewStatus.COMPLETED and review.dossier is None:
        review.dossier = build_review_dossier(review)
    return review


@router.delete("/{review_id}")
async def delete_review_endpoint(review_id: str) -> dict[str, Any]:
    """Delete a saved audit review from SQLite and clean up review-owned uploaded files."""
    deleted = await db_module.db.delete_review(review_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Review '{review_id}' not found.")

    uploaded_pdf = document_cache.get_pdf_path(f"upload:{review_id}")
    if uploaded_pdf is not None:
        try:
            uploaded_pdf.unlink(missing_ok=True)
        except OSError:
            pass

    supp_dir = settings.resolved_data_dir / "supplements" / review_id
    if supp_dir.is_dir():
        shutil.rmtree(supp_dir, ignore_errors=True)

    return {"deleted": True, "review_id": review_id}


@router.get("/{review_id}/pdf")
async def get_review_pdf_endpoint(review_id: str) -> FileResponse:
    """Serve the original PDF file for interactive highlighting in PdfHighlightViewer."""
    pdf_path_str = await db_module.db.get_review_pdf_path(review_id)
    if not pdf_path_str:
        raise HTTPException(status_code=404, detail=f"No PDF associated with review '{review_id}'.")

    pdf_path = Path(pdf_path_str)
    if not pdf_path.is_file():
        raise HTTPException(status_code=404, detail="The associated PDF file does not exist on disk.")

    return FileResponse(
        path=pdf_path,
        media_type="application/pdf",
        filename=f"{review_id}.pdf",
    )


@router.get("/{review_id}/export")
async def export_review_endpoint(
    review_id: str,
    format: str = Query(default="md", pattern="^(md|json)$"),
) -> Response:
    """Export an audit review as Markdown (`format=md`) or structured JSON (`format=json`)."""
    review = await db_module.db.get_review(review_id)
    if review is None:
        raise HTTPException(status_code=404, detail=f"Review '{review_id}' not found.")

    if format == "md":
        markdown_content = build_markdown_report(review)
        return Response(
            content=markdown_content,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{review_id}_report.md"'},
        )

    json_payload = build_json_report(review)
    return JSONResponse(
        content=json_payload,
        headers={"Content-Disposition": f'attachment; filename="{review_id}_report.json"'},
    )


@router.post("/{review_id}/claims/{claim_id}/unlock-pdf", response_model=ReviewResult)
async def unlock_claim_with_pdf_endpoint(
    review_id: str,
    claim_id: str,
    file: UploadFile = File(...),
    paper_id: Optional[str] = Form(default=None),
) -> ReviewResult:
    """Human-in-the-loop paywall unlock: upload a cited PDF to re-verify only one claim."""
    review = await db_module.db.get_review(review_id)
    if review is None:
        raise HTTPException(status_code=404, detail=f"Review '{review_id}' not found.")

    claim = next((c for c in review.claims if c.claim_id == claim_id), None)
    if claim is None:
        raise HTTPException(status_code=404, detail=f"Claim '{claim_id}' not found in '{review_id}'.")

    content = await file.read()
    validate_pdf_bytes(content, file.filename)

    saved_path = document_cache.save_pdf_bytes(f"unlock:{review_id}:{claim_id}", content)
    parsed_doc = await asyncio.to_thread(pdf_parser.parse, saved_path)

    existing_verdict = next((v for v in review.verdicts if v.claim_id == claim_id), None)
    target_paper_id = paper_id.strip() if (paper_id and paper_id.strip()) else None
    if not target_paper_id and existing_verdict and existing_verdict.primary_paper_id:
        target_paper_id = existing_verdict.primary_paper_id
    if not target_paper_id:
        paywall_node = next(
            (
                n
                for n in review.graph.nodes
                if claim_id in (n.data.get("claim_ids") or [])
                and n.data.get("status") == NodeStatus.PAYWALL_BLOCKED.value
            ),
            None,
        )
        if paywall_node is not None:
            target_paper_id = paywall_node.id

    existing_node = (
        next((n for n in review.graph.nodes if n.id == target_paper_id), None)
        if target_paper_id
        else None
    )

    resolved_paper_id = target_paper_id or f"manual_{review_id}_{claim_id}"
    resolved_title = (
        str(existing_node.data.get("title"))
        if (existing_node and existing_node.data.get("title"))
        else parsed_doc.title
    )
    resolved_year = (
        existing_node.data.get("year")
        if (existing_node and existing_node.data.get("year") is not None)
        else infer_document_year(parsed_doc)
    )
    resolved_authors = (
        list(existing_node.data.get("authors") or [])
        if existing_node
        else []
    )
    unlocked_paper = PaperMetadata(
        paper_id=resolved_paper_id,
        title=resolved_title,
        authors=resolved_authors,
        year=int(resolved_year) if isinstance(resolved_year, int) else None,
        doi=existing_node.data.get("doi") if existing_node else None,
        arxiv_id=existing_node.data.get("arxiv_id") if existing_node else None,
        openalex_id=existing_node.data.get("openalex_id") if existing_node else None,
        abstract=parsed_doc.sections.get("Abstract"),
        is_retracted=False,
        source_role=SourceRole.PRIMARY_EMPIRICAL,
    )

    located = passage_locator.locate_in_document(parsed_doc, claim.text, include_tables=True, top_k=5)
    passage_text = (located.text if located else parsed_doc.full_text[:1800]).strip()
    passage_section = located.section if located else "Body"
    passage_bbox = located.bbox if located else None

    role = SourceRole.PRIMARY_EMPIRICAL
    statement_in_paper = passage_text[:320]
    try:
        classification = await source_classifier.classify(
            claim_text=claim.text,
            paper=unlocked_paper,
            passages=(located.candidates if located and located.candidates else [passage_text]),
            from_abstract_only=False,
        )
        role = classification.source_role
        if classification.statement_in_paper:
            statement_in_paper = classification.statement_in_paper
    except Exception:
        pass

    unlocked_paper = unlocked_paper.model_copy(update={"source_role": role})
    hop = TraceHop(
        hop=1,
        paper=unlocked_paper,
        status=NodeStatus.RESOLVED,
        source_role=role,
        passage_text=passage_text,
        passage_section=passage_section,
        passage_bbox=passage_bbox,
        from_abstract_only=False,
        statement_in_paper=statement_in_paper,
        citation_label=(claim.cited_ref_labels[0] if claim.cited_ref_labels else "PDF manual"),
        note="PDF desbloqueado manualmente por el revisor (human-in-the-loop).",
    )
    trace = ClaimTrace(
        claim_id=claim_id,
        hops=[hop],
        primary_hop=hop,
        warnings=["PDF de fuente citado cargado manualmente por el revisor para desbloquear paywall."],
    )

    root_paper = review.root_paper or PaperMetadata(paper_id=f"root_{review_id}", title=review_id)
    v_params = inspect.signature(evidence_verifier.verify).parameters
    v_has_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in v_params.values())
    v_kwargs: dict[str, Any] = {}
    if "language" in v_params or v_has_kw:
        v_kwargs["language"] = review.language
    new_verdict = await evidence_verifier.verify(
        claim=claim,
        root_paper=root_paper,
        trace=trace,
        **v_kwargs,
    )

    updated_verdicts = [v for v in review.verdicts if v.claim_id != claim_id]
    updated_verdicts.append(new_verdict)
    claim_order = {c.claim_id: idx for idx, c in enumerate(review.claims)}
    updated_verdicts.sort(key=lambda v: claim_order.get(v.claim_id, 999))
    review.verdicts = updated_verdicts
    review.overall_fidelity_score = compute_overall_fidelity_score(review.verdicts)

    new_relation = _VERDICT_TO_RELATION.get(new_verdict.verdict, "cites")
    if existing_node is not None:
        existing_node.data["status"] = NodeStatus.RESOLVED.value
        existing_node.data["role"] = role.value
        existing_node.data["verdict"] = new_verdict.verdict.value
        existing_node.data["snippet"] = passage_text[:280]
        claim_ids = list(existing_node.data.get("claim_ids") or [])
        if claim_id not in claim_ids:
            claim_ids.append(claim_id)
            existing_node.data["claim_ids"] = claim_ids
    else:
        hop1_count = sum(1 for n in review.graph.nodes if n.data.get("hop") == 1)
        review.graph.nodes.append(
            GraphNode(
                id=resolved_paper_id,
                type="paperNode",
                data={
                    "paper_id": resolved_paper_id,
                    "title": unlocked_paper.title,
                    "authors": unlocked_paper.authors,
                    "year": unlocked_paper.year,
                    "doi": unlocked_paper.doi,
                    "arxiv_id": unlocked_paper.arxiv_id,
                    "openalex_id": unlocked_paper.openalex_id,
                    "pdf_url": unlocked_paper.pdf_url,
                    "role": role.value,
                    "status": NodeStatus.RESOLVED.value,
                    "is_retracted": False,
                    "hop": 1,
                    "claim_ids": [claim_id],
                    "snippet": passage_text[:280],
                    "verdict": new_verdict.verdict.value,
                },
                position=GraphPosition(x=360.0, y=round(hop1_count * 180.0, 1)),
            )
        )

    edge_updated = False
    for edge in review.graph.edges:
        if edge.data.get("claim_id") == claim_id and edge.target == resolved_paper_id:
            edge.data["relation"] = new_relation
            edge.label = f"{edge.data.get('citation_label') or '[PDF]'} · {new_verdict.verdict.value}"
            edge.animated = new_verdict.verdict in {Verdict.CONTRADICTED, Verdict.OVERGENERALIZED, Verdict.RETRACTED}
            edge_updated = True

    if not edge_updated:
        review.graph.edges.append(
            GraphEdge(
                id=f"{root_paper.paper_id}__{resolved_paper_id}__{claim_id}",
                source=root_paper.paper_id,
                target=resolved_paper_id,
                label=f"{hop.citation_label} · {new_verdict.verdict.value}",
                animated=False,
                data={
                    "claim_id": claim_id,
                    "citation_label": hop.citation_label,
                    "relation": new_relation,
                },
            )
        )

    await db_module.db.upsert_paper(unlocked_paper)
    review.dossier = build_review_dossier(review, language=review.language)
    await db_module.db.save_review_result(review)
    return review
