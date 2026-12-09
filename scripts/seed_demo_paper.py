"""Idempotent offline demo seeder generating 2 realistic PDFs, exact BoundingBoxes, and SQLite reviews.

Run from project root:
    uv run python scripts/seed_demo_paper.py
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

import pymupdf as fitz

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.config import settings
from app.domain.enums import (
    ClaimType,
    DriftSeverity,
    NodeStatus,
    ReviewStatus,
    SourceRole,
    Verdict,
)
from app.domain.schemas import (
    DriftStep,
    EvidenceVerdict,
    ExtractedClaim,
    PaperMetadata,
    QuantitativeMetrics,
    ReviewResult,
    TextSpan,
)
from app.ingestion.pdf_parser import PDFParser, locate_quote_bbox
from app.storage.database import db
from app.tracing.graph_builder import GraphBuilder
from app.verification.verifier import compute_overall_fidelity_score


def _render_academic_pdf(output_path: Path, pages: list[list[tuple[str, float, bool]]]) -> Path:
    """Create a clean, realistic multi-page academic PDF with PyMuPDF."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()

    for page_blocks in pages:
        page = doc.new_page(width=612, height=792)
        y = 54.0
        for text, fontsize, is_heading in page_blocks:
            fontname = "hebo" if is_heading else "helv"
            chars_per_line = max(40, int(500 / (fontsize * 0.52)))
            est_lines = sum(max(1, (len(ln) // chars_per_line) + 1) for ln in text.splitlines())
            height = max(24.0, est_lines * fontsize * 1.45 + 8.0)

            rect = fitz.Rect(54, y, 558, min(755, y + height))
            page.insert_textbox(rect, text, fontsize=fontsize, fontname=fontname, lineheight=1.3)
            y += height + (6.0 if is_heading else 10.0)

    doc.save(output_path)
    doc.close()
    return output_path


async def _seed_demo_drift_retraction(parser: PDFParser) -> ReviewResult:
    """Seed Demo 1: Biomedical/AI paper showcasing SUPPORTED, 2-hop OVERGENERALIZED drift, RETRACTED, and PAYWALL."""
    review_id = "demo-drift-retraction"
    pdf_path = settings.pdf_cache_dir / f"{review_id}.pdf"

    quote_1 = (
        "In our multicenter validation cohort (N=420 acute stroke patients), the multimodal triage model "
        "achieved an AUROC of 0.91 (95% CI 0.88-0.94, p < 0.001), reducing door-to-needle triage time by 24%."
    )
    quote_2 = (
        "Prior clinical literature conclusively proves that Peptide NV-7 prevents neuronal death "
        "in human ischemic stroke patients and improves 90-day neurological recovery [1]."
    )
    quote_3 = (
        "Furthermore, serum Biomarker K-19 achieves 99.4% diagnostic sensitivity within 30 minutes of symptom onset "
        "and replaces early CT perfusion imaging [2]."
    )
    quote_4 = (
        "A decade-long proprietary hospital consortium registry reported zero device-related adverse events "
        "across 14,000 automated triage deployments [3]."
    )

    _render_academic_pdf(
        pdf_path,
        pages=[
            [
                (
                    "Clinical Promises of Biomarker-Guided Neuroprotection and Multimodal AI Triage: A Translational Review",
                    15.5,
                    True,
                ),
                ("Elena Vance, M.D., Ph.D. · Marcus Chen, Ph.D. · Sofia Alvarez, M.D. (2025)", 10.0, False),
                ("Abstract", 12.0, True),
                (
                    "Rapid diagnosis and neuroprotection remain central challenges in acute ischemic stroke care. "
                    "We report multicenter validation outcomes for our multimodal AI triage model and synthesize "
                    "translational biomarker candidates proposed for emergency deployment.",
                    10.5,
                    False,
                ),
                ("1. Introduction", 12.0, True),
                (quote_2, 10.5, False),
                (quote_3, 10.5, False),
                (quote_4, 10.5, False),
            ],
            [
                ("2. Results", 12.0, True),
                (quote_1, 10.5, False),
                (
                    "Table 1: Validation Cohort Performance (N=420). Multimodal AI AUROC = 0.91 (95% CI 0.88-0.94); "
                    "Baseline NIHSS-only AUROC = 0.78 (p < 0.001); Median triage reduction = 24% (11.2 minutes).",
                    10.0,
                    False,
                ),
                ("3. Discussion", 12.0, True),
                (
                    "Our prospective validation confirms substantial workflow acceleration in real emergency rooms. "
                    "However, downstream neuroprotective adjuncts require strict verification against primary data.",
                    10.5,
                    False,
                ),
                ("References", 12.0, True),
                (
                    "[1] Morales R. & Lin T. (2022). Emerging Neuroprotective Peptides in Stroke Care: A Narrative Review. "
                    "Journal of Translational Neurology. doi:10.5555/jtn.2022.410",
                    9.5,
                    False,
                ),
                (
                    "[2] Krane D. et al. (2020). Ultra-Rapid Serum Biomarker K-19 for Acute Stroke Triage. "
                    "Clinical Diagnostics Bulletin. doi:10.5555/cdb.2020.992 [RETRACTED]",
                    9.5,
                    False,
                ),
                (
                    "[3] Global Proprietary AI Triage Consortium (2023). Ten-Year Post-Market Safety Registry. "
                    "Closed Medical Proceedings. doi:10.5555/cmp.2023.778",
                    9.5,
                    False,
                ),
            ],
        ],
    )

    doc = parser.parse(pdf_path)

    bbox_1 = locate_quote_bbox(doc, quote_1)
    bbox_2 = locate_quote_bbox(doc, quote_2)
    bbox_3 = locate_quote_bbox(doc, quote_3)
    bbox_4 = locate_quote_bbox(doc, quote_4)
    assert all(b is not None for b in (bbox_1, bbox_2, bbox_3, bbox_4)), (
        "Failed to compute exact BoundingBoxes on demo-drift-retraction PDF"
    )

    root_paper = PaperMetadata(
        paper_id="W_DEMO_ROOT_1",
        title="Clinical Promises of Biomarker-Guided Neuroprotection and Multimodal AI Triage: A Translational Review",
        authors=["Elena Vance", "Marcus Chen", "Sofia Alvarez"],
        year=2025,
        doi="10.5555/scitrace.demo.2025.001",
        openalex_id="W_DEMO_ROOT_1",
        venue="Translational AI Medicine",
        abstract=doc.sections.get("Abstract"),
        is_retracted=False,
        source_role=SourceRole.SECONDARY_REVIEW,
    )
    bridge_paper = PaperMetadata(
        paper_id="W_DEMO_BRIDGE_1",
        title="Emerging Neuroprotective Peptides in Stroke Care: A Narrative Review",
        authors=["R. Morales", "T. Lin"],
        year=2022,
        doi="10.5555/jtn.2022.410",
        openalex_id="W_DEMO_BRIDGE_1",
        venue="Journal of Translational Neurology",
        is_retracted=False,
        source_role=SourceRole.BRIDGE_CITATION,
    )
    primary_invitro = PaperMetadata(
        paper_id="W_DEMO_PRIMARY_INVITRO",
        title="Preliminary In Vitro Screening of Peptide NV-7 Under Oxygen-Glucose Deprivation",
        authors=["K. Takahashi", "H. Sato"],
        year=2019,
        doi="10.5555/invitro.2019.104",
        openalex_id="W_DEMO_PRIMARY_INVITRO",
        venue="Cellular Neurobiology Letters",
        is_retracted=False,
        source_role=SourceRole.PRIMARY_EMPIRICAL,
    )
    retracted_paper = PaperMetadata(
        paper_id="W_DEMO_RETRACTED_K19",
        title="Ultra-Rapid Serum Biomarker K-19 for Acute Stroke Triage",
        authors=["D. Krane", "P. Mercer"],
        year=2020,
        doi="10.5555/cdb.2020.992",
        openalex_id="W_DEMO_RETRACTED_K19",
        venue="Clinical Diagnostics Bulletin",
        is_retracted=True,
        source_role=SourceRole.PRIMARY_EMPIRICAL,
    )
    paywall_paper = PaperMetadata(
        paper_id="W_DEMO_PAYWALL_REG",
        title="Ten-Year Post-Market Safety Registry of Automated Clinical Triage",
        authors=["Global Proprietary AI Triage Consortium"],
        year=2023,
        doi="10.5555/cmp.2023.778",
        openalex_id="W_DEMO_PAYWALL_REG",
        venue="Closed Medical Proceedings",
        is_retracted=False,
        source_role=SourceRole.UNKNOWN,
    )

    for paper in (root_paper, bridge_paper, primary_invitro, retracted_paper, paywall_paper):
        await db.upsert_paper(paper)

    claims = [
        ExtractedClaim(
            claim_id="claim_1",
            text="El modelo multimodal de triaje alcanzó AUROC 0.91 (p < 0.001, N=420) y redujo el tiempo door-to-needle en 24%.",
            claim_type=ClaimType.OWN_FINDING,
            source_span=TextSpan(quote=quote_1, section="Results", bbox=bbox_1),
            cited_ref_labels=[],
            metrics=QuantitativeMetrics(
                sample_size="N=420",
                p_value="p < 0.001",
                effect_size="AUROC 0.91 (-24% tiempo)",
                confidence_interval="95% CI 0.88-0.94",
                population_or_dataset="Pacientes con ACV isquémico agudo",
            ),
        ),
        ExtractedClaim(
            claim_id="claim_2",
            text="La literatura clínica demuestra de forma concluyente que el péptido NV-7 previene la muerte neuronal y mejora la recuperación a 90 días en pacientes humanos con ACV.",
            claim_type=ClaimType.CITED_CLAIM,
            source_span=TextSpan(quote=quote_2, section="Introduction", bbox=bbox_2),
            cited_ref_labels=["[1]"],
            metrics=QuantitativeMetrics(
                population_or_dataset="Pacientes humanos con ACV isquémico",
                effect_size="Prevención de muerte neuronal / mejora 90 días",
            ),
        ),
        ExtractedClaim(
            claim_id="claim_3",
            text="El biomarcador sérico K-19 logra 99.4% de sensibilidad diagnóstica en 30 minutos y reemplaza la perfusión por TC temprana.",
            claim_type=ClaimType.CITED_CLAIM,
            source_span=TextSpan(quote=quote_3, section="Introduction", bbox=bbox_3),
            cited_ref_labels=["[2]"],
            metrics=QuantitativeMetrics(
                effect_size="99.4% sensibilidad en 30 min",
            ),
        ),
        ExtractedClaim(
            claim_id="claim_4",
            text="Un registro consorciado propietario de 10 años reportó cero eventos adversos en 14,000 despliegues automatizados.",
            claim_type=ClaimType.CITED_CLAIM,
            source_span=TextSpan(quote=quote_4, section="Introduction", bbox=bbox_4),
            cited_ref_labels=["[3]"],
            metrics=QuantitativeMetrics(
                sample_size="14,000 despliegues",
                effect_size="0 eventos adversos",
            ),
        ),
    ]

    verdicts = [
        EvidenceVerdict(
            claim_id="claim_1",
            verdict=Verdict.SUPPORTED,
            confidence=0.96,
            drift_severity=DriftSeverity.NONE,
            summary="Los resultados internos y la Tabla 1 (pág. 2) corroboran fielmente el AUROC de 0.91 (IC 95% 0.88-0.94, p < 0.001) y la reducción de 24% en la cohorte multicéntrica de N=420.",
            methodology_strength="Internal Table/Result (Multicenter validation cohort, N=420)",
            source_quote="Table 1: Validation Cohort Performance (N=420). Multimodal AI AUROC = 0.91 (95% CI 0.88-0.94); Baseline NIHSS-only AUROC = 0.78 (p < 0.001); Median triage reduction = 24% (11.2 minutes).",
            primary_paper_id=root_paper.paper_id,
            drift_timeline=[],
            warnings=[],
        ),
        EvidenceVerdict(
            claim_id="claim_2",
            verdict=Verdict.OVERGENERALIZED,
            confidence=0.94,
            drift_severity=DriftSeverity.MAJOR_DISTORTION,
            summary="Rastreado 2 saltos atrás: [1] es una revisión narrativa puente que cita un ensayo preliminar in vitro (Takahashi & Sato, 2019; n=18 cultivos celulares). No existe evidencia clínica en humanos ni seguimiento a 90 días.",
            methodology_strength="Preliminary in vitro cell-culture assay (n=18 plates, no animal or human trials)",
            source_quote="In cultured rodent cortical neurons subjected to oxygen-glucose deprivation (n=18 wells), Peptide NV-7 modestly delayed apoptotic marker expression at 6 hours; in vivo and clinical efficacy remain untested.",
            primary_paper_id=primary_invitro.paper_id,
            drift_timeline=[
                DriftStep(
                    hop=0,
                    paper_id=root_paper.paper_id,
                    paper_title=root_paper.title,
                    year=2025,
                    statement_in_paper="Prior clinical literature conclusively proves that Peptide NV-7 prevents neuronal death in human ischemic stroke patients and improves 90-day neurological recovery.",
                    hedge_level="absolute",
                    distortion_note="Afirmación categórica en humanos con resultado clínico a 90 días inexistente en el estudio original.",
                ),
                DriftStep(
                    hop=1,
                    paper_id=bridge_paper.paper_id,
                    paper_title=bridge_paper.title,
                    year=2022,
                    statement_in_paper="Peptide NV-7 shows strong neuroprotective potential against ischemic neuronal death in stroke models [14].",
                    hedge_level="moderate",
                    distortion_note="La revisión puente omitió que la evidencia era únicamente in vitro (n=18 cultivos) y usó el término ambiguo 'stroke models'.",
                ),
                DriftStep(
                    hop=2,
                    paper_id=primary_invitro.paper_id,
                    paper_title=primary_invitro.title,
                    year=2019,
                    statement_in_paper="In cultured rodent cortical neurons (n=18 wells), Peptide NV-7 modestly delayed apoptotic markers at 6h; in vivo and clinical efficacy remain untested.",
                    hedge_level="cautious",
                    distortion_note="Evidencia primaria original: ensayo celular preliminar con advertencia explícita de ausencia de pruebas clínicas.",
                ),
            ],
            warnings=[
                "Salto de dominio extremo: cultivo celular in vitro (n=18) citado como eficacia clínica probada en humanos.",
                "Cita secundaria (teléfono descompuesto): el artículo auditado citó una revisión puente (2022) en lugar del estudio primario (2019).",
            ],
        ),
        EvidenceVerdict(
            claim_id="claim_3",
            verdict=Verdict.RETRACTED,
            confidence=0.99,
            drift_severity=DriftSeverity.NONE,
            summary="La afirmación se apoya directamente en Krane et al. (2020), un artículo oficialmente RETRACTADO en OpenAlex por duplicación de imágenes y manipulación de controles experimentales.",
            methodology_strength="Retracted publication (invalidated evidence)",
            source_quote="Retraction Notice (2022): The Editors have retracted this article after forensic image review revealed duplicated Western blot lanes and fabricated diagnostic calibration curves.",
            primary_paper_id=retracted_paper.paper_id,
            drift_timeline=[],
            warnings=[
                "ALERTA DE INTEGRIDAD: La fuente 'Ultra-Rapid Serum Biomarker K-19 for Acute Stroke Triage' está marcada como RETRACTADA (is_retracted=true).",
            ],
        ),
        EvidenceVerdict(
            claim_id="claim_4",
            verdict=Verdict.UNVERIFIABLE,
            confidence=0.35,
            drift_severity=DriftSeverity.NONE,
            summary="No se pudo verificar el hallazgo contra evidencia primaria: el registro citado está bloqueado por paywall sin PDF open-access ni abstract suficiente.",
            methodology_strength="Unavailable (Paywall-blocked proprietary proceedings)",
            source_quote=None,
            primary_paper_id=paywall_paper.paper_id,
            drift_timeline=[],
            warnings=[
                "Paywall / PDF no disponible y sin abstract suficiente para 'Ten-Year Post-Market Safety Registry of Automated Clinical Triage'.",
            ],
        ),
    ]

    gb = GraphBuilder()
    gb.add_node(root_paper, hop=0, status=NodeStatus.RESOLVED, claim_id="claim_1", snippet=quote_1, verdict=Verdict.SUPPORTED)
    gb.add_node(root_paper, hop=0, status=NodeStatus.RESOLVED, claim_id="claim_2")
    gb.add_node(root_paper, hop=0, status=NodeStatus.RESOLVED, claim_id="claim_3")
    gb.add_node(root_paper, hop=0, status=NodeStatus.RESOLVED, claim_id="claim_4")

    gb.add_node(
        bridge_paper,
        hop=1,
        status=NodeStatus.RESOLVED,
        claim_id="claim_2",
        snippet="Peptide NV-7 shows strong neuroprotective potential against ischemic neuronal death in stroke models [14].",
        role_override=SourceRole.BRIDGE_CITATION,
    )
    gb.add_node(
        primary_invitro,
        hop=2,
        status=NodeStatus.RESOLVED,
        claim_id="claim_2",
        snippet="In cultured rodent cortical neurons (n=18 wells), Peptide NV-7 modestly delayed apoptotic markers at 6h.",
        verdict=Verdict.OVERGENERALIZED,
        role_override=SourceRole.PRIMARY_EMPIRICAL,
    )
    gb.add_node(
        retracted_paper,
        hop=1,
        status=NodeStatus.RETRACTED,
        claim_id="claim_3",
        snippet="Retraction Notice: duplicated Western blot lanes and fabricated calibration curves.",
        verdict=Verdict.RETRACTED,
    )
    gb.add_node(
        paywall_paper,
        hop=1,
        status=NodeStatus.PAYWALL_BLOCKED,
        claim_id="claim_4",
        snippet="Texto completo bajo paywall; sin versión open-access disponible.",
        verdict=Verdict.UNVERIFIABLE,
    )

    gb.add_edge(root_paper.paper_id, root_paper.paper_id, claim_id="claim_1", citation_label="Tabla 1 / Results", relation="supports", label="Evidencia interna")
    gb.add_edge(root_paper.paper_id, bridge_paper.paper_id, claim_id="claim_2", citation_label="[1]", relation="overgeneralized", label="[1] cita puente", animated=True)
    gb.add_edge(bridge_paper.paper_id, primary_invitro.paper_id, claim_id="claim_2", citation_label="[14]", relation="overgeneralized", label="[14] origen in vitro", animated=True)
    gb.add_edge(root_paper.paper_id, retracted_paper.paper_id, claim_id="claim_3", citation_label="[2]", relation="retracted", label="[2] RETRACTADO", animated=True)
    gb.add_edge(root_paper.paper_id, paywall_paper.paper_id, claim_id="claim_4", citation_label="[3]", relation="paywall_blocked", label="[3] PAYWALL", animated=True)

    result = ReviewResult(
        review_id=review_id,
        status=ReviewStatus.COMPLETED,
        root_paper=root_paper,
        claims=claims,
        verdicts=verdicts,
        graph=gb.build(),
        overall_fidelity_score=compute_overall_fidelity_score(verdicts),
        created_at=datetime.now(timezone.utc),
        error=None,
    )
    await db.save_review_result(result, pdf_path=str(pdf_path))
    return result


async def _seed_demo_clean_paper(parser: PDFParser) -> ReviewResult:
    """Seed Demo 2: Rigorous, high-fidelity (~92/100) paper with verified primary sources."""
    review_id = "demo-clean-paper"
    pdf_path = settings.pdf_cache_dir / f"{review_id}.pdf"

    quote_1 = (
        "Across 1,200 de-identified hospital discharge summaries, our sparse attention architecture "
        "reduced factual omission errors by 31% compared with dense baselines (p = 0.002, 95% CI 22%-39%)."
    )
    quote_2 = (
        "Standard self-attention scales quadratically O(n^2) with sequence length, motivating sparse "
        "factorization for multi-document clinical timelines [1]."
    )
    quote_3 = (
        "Prior randomized clinician evaluations on MIMIC-IV showed that grounded citation links "
        "cut manual chart verification time by 42% (N=84 physicians) [2]."
    )
    quote_4 = (
        "Secondary hospital IT integration cost estimates were referenced from a closed industry report [3]."
    )

    _render_academic_pdf(
        pdf_path,
        pages=[
            [
                ("Calibrated Sparse Attention for Long-Context Clinical Summarization: A Reproducible Benchmark", 15.5, True),
                ("Daniela Ortega, Ph.D. · Liam Patel, Ph.D. · Mei-Ling Zhou, Ph.D. (2025)", 10.0, False),
                ("Abstract", 12.0, True),
                (
                    "We present a reproducible benchmark of calibrated sparse attention on long-context clinical "
                    "discharge summarization, releasing open code, evaluation splits, and per-claim citation anchors.",
                    10.5,
                    False,
                ),
                ("1. Introduction", 12.0, True),
                (quote_2, 10.5, False),
                (quote_3, 10.5, False),
                (quote_4, 10.5, False),
            ],
            [
                ("2. Results", 12.0, True),
                (quote_1, 10.5, False),
                (
                    "Table 1: Benchmark Results (N=1,200 clinical discharge summaries). Sparse Calibrated Attention: "
                    "Omission rate = 4.1% vs Dense Baseline = 5.9% (-31% relative error, p = 0.002, 95% CI 22%-39%).",
                    10.0,
                    False,
                ),
                ("References", 12.0, True),
                (
                    "[1] Vaswani A. et al. (2017). Attention Is All You Need. Advances in Neural Information "
                    "Processing Systems (NeurIPS). arXiv:1706.03762",
                    9.5,
                    False,
                ),
                (
                    "[2] Alvarez J. & Kim S. (2024). Grounded Clinical Citations in Physician Verification Workflows: "
                    "A Randomized Study on MIMIC-IV. JAMIA. doi:10.5555/jamia.2024.118",
                    9.5,
                    False,
                ),
                (
                    "[3] HealthTech Advisory Group (2024). Enterprise EHR Integration Cost Survey. "
                    "Subscription Report. doi:10.5555/htag.2024.009",
                    9.5,
                    False,
                ),
            ],
        ],
    )

    doc = parser.parse(pdf_path)

    bbox_1 = locate_quote_bbox(doc, quote_1)
    bbox_2 = locate_quote_bbox(doc, quote_2)
    bbox_3 = locate_quote_bbox(doc, quote_3)
    bbox_4 = locate_quote_bbox(doc, quote_4)
    assert all(b is not None for b in (bbox_1, bbox_2, bbox_3, bbox_4)), (
        "Failed to compute exact BoundingBoxes on demo-clean-paper PDF"
    )

    root_paper = PaperMetadata(
        paper_id="W_DEMO_CLEAN_ROOT",
        title="Calibrated Sparse Attention for Long-Context Clinical Summarization: A Reproducible Benchmark",
        authors=["Daniela Ortega", "Liam Patel", "Mei-Ling Zhou"],
        year=2025,
        doi="10.5555/scitrace.demo.2025.002",
        openalex_id="W_DEMO_CLEAN_ROOT",
        venue="Machine Learning for Healthcare",
        abstract=doc.sections.get("Abstract"),
        is_retracted=False,
        source_role=SourceRole.PRIMARY_EMPIRICAL,
    )
    vaswani = PaperMetadata(
        paper_id="arxiv:1706.03762",
        title="Attention Is All You Need",
        authors=["Ashish Vaswani", "Noam Shazeer", "Niki Parmar"],
        year=2017,
        arxiv_id="1706.03762",
        venue="NeurIPS 2017",
        is_retracted=False,
        source_role=SourceRole.PRIMARY_EMPIRICAL,
    )
    jamia_rct = PaperMetadata(
        paper_id="W_DEMO_JAMIA_2024",
        title="Grounded Clinical Citations in Physician Verification Workflows: A Randomized Study on MIMIC-IV",
        authors=["J. Alvarez", "S. Kim"],
        year=2024,
        doi="10.5555/jamia.2024.118",
        openalex_id="W_DEMO_JAMIA_2024",
        venue="JAMIA",
        is_retracted=False,
        source_role=SourceRole.PRIMARY_EMPIRICAL,
    )
    closed_report = PaperMetadata(
        paper_id="W_DEMO_CLOSED_COST",
        title="Enterprise EHR Integration Cost Survey",
        authors=["HealthTech Advisory Group"],
        year=2024,
        doi="10.5555/htag.2024.009",
        openalex_id="W_DEMO_CLOSED_COST",
        venue="Subscription Report",
        is_retracted=False,
        source_role=SourceRole.UNKNOWN,
    )

    for paper in (root_paper, vaswani, jamia_rct, closed_report):
        await db.upsert_paper(paper)

    claims = [
        ExtractedClaim(
            claim_id="claim_1",
            text="La arquitectura de atención dispersa calibrada redujo errores de omisión factual en 31% sobre 1,200 resúmenes de alta (p = 0.002).",
            claim_type=ClaimType.OWN_FINDING,
            source_span=TextSpan(quote=quote_1, section="Results", bbox=bbox_1),
            cited_ref_labels=[],
            metrics=QuantitativeMetrics(
                sample_size="N=1,200 resúmenes",
                p_value="p = 0.002",
                effect_size="-31% error de omisión",
                confidence_interval="95% CI 22%-39%",
                population_or_dataset="Hospital discharge summaries",
            ),
        ),
        ExtractedClaim(
            claim_id="claim_2",
            text="La autoatención estándar escala cuadráticamente O(n^2) respecto a la longitud de la secuencia.",
            claim_type=ClaimType.CITED_CLAIM,
            source_span=TextSpan(quote=quote_2, section="Introduction", bbox=bbox_2),
            cited_ref_labels=["[1]"],
            metrics=None,
        ),
        ExtractedClaim(
            claim_id="claim_3",
            text="Una evaluación clínica aleatorizada en MIMIC-IV demostró que los enlaces de citas verificadas redujeron en 42% el tiempo de verificación manual (N=84 médicos).",
            claim_type=ClaimType.CITED_CLAIM,
            source_span=TextSpan(quote=quote_3, section="Introduction", bbox=bbox_3),
            cited_ref_labels=["[2]"],
            metrics=QuantitativeMetrics(
                sample_size="N=84 médicos",
                effect_size="-42% tiempo de verificación",
                population_or_dataset="MIMIC-IV",
            ),
        ),
        ExtractedClaim(
            claim_id="claim_4",
            text="Las estimaciones de costos de integración hospitalaria provienen de un reporte industrial cerrado.",
            claim_type=ClaimType.METHODOLOGY_CONTEXT,
            source_span=TextSpan(quote=quote_4, section="Introduction", bbox=bbox_4),
            cited_ref_labels=["[3]"],
            metrics=None,
        ),
    ]

    verdicts = [
        EvidenceVerdict(
            claim_id="claim_1",
            verdict=Verdict.SUPPORTED,
            confidence=0.97,
            drift_severity=DriftSeverity.NONE,
            summary="Verificado directamente en la Tabla 1 (pág. 2): tasa de omisión de 4.1% frente a 5.9% en baseline denso (-31% relativo, p = 0.002, N=1,200).",
            methodology_strength="Internal Table/Result (Reproducible benchmark, N=1,200)",
            source_quote="Table 1: Benchmark Results (N=1,200 clinical discharge summaries). Sparse Calibrated Attention: Omission rate = 4.1% vs Dense Baseline = 5.9% (-31% relative error, p = 0.002, 95% CI 22%-39%).",
            primary_paper_id=root_paper.paper_id,
            drift_timeline=[],
            warnings=[],
        ),
        EvidenceVerdict(
            claim_id="claim_2",
            verdict=Verdict.SUPPORTED,
            confidence=0.98,
            drift_severity=DriftSeverity.NONE,
            summary="Vaswani et al. (2017), Tabla 1, establece exactamente la complejidad por capa de Self-Attention como O(n^2 · d).",
            methodology_strength="Primary theoretical & empirical architecture paper (NeurIPS 2017)",
            source_quote="Table 1: Maximum path lengths, per-layer complexity O(n^2 · d) and minimum number of sequential operations for Self-Attention.",
            primary_paper_id=vaswani.paper_id,
            drift_timeline=[
                DriftStep(
                    hop=0,
                    paper_id=root_paper.paper_id,
                    paper_title=root_paper.title,
                    year=2025,
                    statement_in_paper="Standard self-attention scales quadratically O(n^2) with sequence length.",
                    hedge_level="moderate",
                    distortion_note="Fiel al análisis de complejidad del artículo original.",
                ),
                DriftStep(
                    hop=1,
                    paper_id=vaswani.paper_id,
                    paper_title=vaswani.title,
                    year=2017,
                    statement_in_paper="Self-Attention per-layer complexity is O(n^2 · d), quadratic in sequence length n.",
                    hedge_level="moderate",
                    distortion_note="Fuente primaria exacta sin distorsión semántica.",
                ),
            ],
            warnings=[],
        ),
        EvidenceVerdict(
            claim_id="claim_3",
            verdict=Verdict.SUPPORTED,
            confidence=0.95,
            drift_severity=DriftSeverity.NONE,
            summary="El estudio aleatorizado primario en JAMIA (2024) con N=84 médicos en MIMIC-IV reportó exactamente 42% de reducción en el tiempo de verificación manual.",
            methodology_strength="Randomized clinician evaluation (N=84 physicians, MIMIC-IV)",
            source_quote="Among 84 participating clinicians reviewing MIMIC-IV cases, grounded sentence-level citation links reduced manual verification time by 42.1% (p < 0.001).",
            primary_paper_id=jamia_rct.paper_id,
            drift_timeline=[
                DriftStep(
                    hop=0,
                    paper_id=root_paper.paper_id,
                    paper_title=root_paper.title,
                    year=2025,
                    statement_in_paper="Grounded citation links cut manual chart verification time by 42% (N=84 physicians).",
                    hedge_level="moderate",
                    distortion_note="Cifra, diseño aleatorizado y tamaño muestral reportados con fidelidad.",
                ),
                DriftStep(
                    hop=1,
                    paper_id=jamia_rct.paper_id,
                    paper_title=jamia_rct.title,
                    year=2024,
                    statement_in_paper="Grounded sentence-level citation links reduced manual verification time by 42.1% (N=84 clinicians, p < 0.001).",
                    hedge_level="moderate",
                    distortion_note="Evidencia primaria exacta sin exageración.",
                ),
            ],
            warnings=[],
        ),
        EvidenceVerdict(
            claim_id="claim_4",
            verdict=Verdict.UNVERIFIABLE,
            confidence=0.4,
            drift_severity=DriftSeverity.NONE,
            summary="Reporte secundario bajo suscripción cerrada sin acceso abierto (solo citado como contexto de costos).",
            methodology_strength="Unavailable (Subscription industry report)",
            source_quote=None,
            primary_paper_id=closed_report.paper_id,
            drift_timeline=[],
            warnings=["Fuente de contexto bajo paywall; los hallazgos empíricos principales sí están 100% verificados."],
        ),
    ]

    gb = GraphBuilder()
    gb.add_node(root_paper, hop=0, status=NodeStatus.RESOLVED, claim_id="claim_1", snippet=quote_1, verdict=Verdict.SUPPORTED)
    gb.add_node(root_paper, hop=0, status=NodeStatus.RESOLVED, claim_id="claim_2")
    gb.add_node(root_paper, hop=0, status=NodeStatus.RESOLVED, claim_id="claim_3")
    gb.add_node(root_paper, hop=0, status=NodeStatus.RESOLVED, claim_id="claim_4")

    gb.add_node(vaswani, hop=1, status=NodeStatus.RESOLVED, claim_id="claim_2", snippet="Self-Attention per-layer complexity O(n^2 · d).", verdict=Verdict.SUPPORTED)
    gb.add_node(jamia_rct, hop=1, status=NodeStatus.RESOLVED, claim_id="claim_3", snippet="Reduced manual verification time by 42.1% (N=84 clinicians).", verdict=Verdict.SUPPORTED)
    gb.add_node(closed_report, hop=1, status=NodeStatus.PAYWALL_BLOCKED, claim_id="claim_4", snippet="Reporte industrial bajo paywall.", verdict=Verdict.UNVERIFIABLE)

    gb.add_edge(root_paper.paper_id, root_paper.paper_id, claim_id="claim_1", citation_label="Tabla 1 / Results", relation="supports", label="Evidencia interna")
    gb.add_edge(root_paper.paper_id, vaswani.paper_id, claim_id="claim_2", citation_label="[1]", relation="supports", label="[1] soportado")
    gb.add_edge(root_paper.paper_id, jamia_rct.paper_id, claim_id="claim_3", citation_label="[2]", relation="supports", label="[2] soportado")
    gb.add_edge(root_paper.paper_id, closed_report.paper_id, claim_id="claim_4", citation_label="[3]", relation="paywall_blocked", label="[3] PAYWALL")

    result = ReviewResult(
        review_id=review_id,
        status=ReviewStatus.COMPLETED,
        root_paper=root_paper,
        claims=claims,
        verdicts=verdicts,
        graph=gb.build(),
        overall_fidelity_score=compute_overall_fidelity_score(verdicts),
        created_at=datetime.now(timezone.utc),
        error=None,
    )
    await db.save_review_result(result, pdf_path=str(pdf_path))
    return result


async def main() -> None:
    await db.init_db()
    parser = PDFParser()

    demo_1 = await _seed_demo_drift_retraction(parser)
    demo_2 = await _seed_demo_clean_paper(parser)

    print(
        f"[OK] Seeded '{demo_1.review_id}': score={demo_1.overall_fidelity_score}/100, "
        f"claims={len(demo_1.claims)}, nodes={len(demo_1.graph.nodes)}"
    )
    print(
        f"[OK] Seeded '{demo_2.review_id}': score={demo_2.overall_fidelity_score}/100, "
        f"claims={len(demo_2.claims)}, nodes={len(demo_2.graph.nodes)}"
    )
    print(f"[OK] SQLite DB ready at: {settings.sqlite_path}")


if __name__ == "__main__":
    asyncio.run(main())
