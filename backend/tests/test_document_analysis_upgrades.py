"""Regression and feature tests for SciTrace document analysis upgrades."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import openpyxl
import pymupdf as fitz
import pytest
from PIL import Image

from app.data_profiler import profile_datasets
from app.domain.enums import ClaimType
from app.domain.schemas import (
    BoundingBox,
    ExtractedClaim,
    PaperMetadata,
    ReviewResult,
    TextSpan,
)
from app.effect_size import run_effect_size_audit
from app.extraction.claim_extractor import (
    ClaimExtractionResponse,
    ClaimExtractor,
    _QuoteRepairResponse,
    _RawExtractedClaim,
    _RepairedQuoteItem,
    build_extraction_chunks,
)
from app.forensics import run_forensic_audit
from app.grounding import run_grounding_check
from app.ingestion.pdf_parser import PDFParser, ParsedBlock, ParsedDocument, ParsedTable, locate_quote_bbox
from app.ingestion.supplement_analyzer import analyze_supplements
from app.retraction_check import _MAX_DOIS_PER_PAPER, extract_dois_from_text
from app.stats_check import normalize_locale_decimals, run_statistical_audit
from app.storage.database import Database
from app.table_text_check import run_table_text_audit


def test_normalize_locale_decimals_preserves_thousands_ftests_and_citations() -> None:
    raw = (
        "En 1,250 pacientes [1,2], F(2,45) = 3,12, p = 0,049; "
        "tasa 53,2% y diferencia 0,0012 frente a 12,5%."
    )
    normalized = normalize_locale_decimals(raw)
    assert "1,250" in normalized
    assert "[1,2]" in normalized
    assert "F(2,45)" in normalized
    assert "= 3.12," in normalized
    assert "p = 0.049" in normalized
    assert "53.2%" in normalized
    assert "0.0012" in normalized
    assert "12.5%" in normalized


def test_stats_check_scipy_t_f_and_spanish_decimals() -> None:
    pages = {
        1: "Resultados: t(28) = 0,50; p < 0,01 y F(2, 30) = 0,10; p = 0,002. Además 53,2% (n=10)."
    }
    audit = run_statistical_audit(pages)
    assert audit.checked_count >= 3
    assert audit.clean is False
    types = {a.type for a in audit.alerts}
    assert "pvalue_mismatch" in types
    assert "grim_violation" in types


def test_table_text_ignores_figure_numbers_and_unrelated_columns_across_tables() -> None:
    """Must not compare Figura/Tabla numbers or cm heights against an unrelated ml watering table."""
    table_watering = ParsedTable(
        page=8,
        markdown="| Condición | Ubicación | Riego diario |\n| --- | --- | --- |\n| Silencio | Interior | 50 |\n| Clásica | Ventana | 80 |",
        bbox=BoundingBox(page=8, x0=10, y0=10, x1=300, y1=100, page_width=600, page_height=800),
    )
    table_height = ParsedTable(
        page=11,
        markdown="| Condición | Media (cm) | Desv. estándar |\n| --- | --- | --- |\n| Silencio | 12.1 | 1.9 |\n| Clásica | 12.9 | 2.1 |",
        bbox=BoundingBox(page=11, x0=10, y0=10, x1=300, y1=100, page_width=600, page_height=800),
    )
    sections = {
        "Results": (
            "La Tabla 4 y la Figura 1 muestran la altura en el día 28 para Silencio con media de 12,1 cm "
            "y desviación estándar 1,9 cm frente a Clásica con media de 12,9 cm. 10."
        )
    }
    audit = run_table_text_audit(sections, [table_watering, table_height])
    assert audit.clean is True
    assert audit.alerts == []


def test_table_text_and_effect_size_spanish_decimal_commas() -> None:
    table = ParsedTable(
        page=2,
        markdown="| Grupo | Sensibilidad (%) |\n| --- | --- |\n| Cohorte renal | 45,0% |",
        bbox=BoundingBox(page=2, x0=10, y0=10, x1=300, y1=100, page_width=600, page_height=800),
    )
    sections = {
        "Results": (
            "En la cohorte renal la sensibilidad fue de 82,5% según la tabla de validación. "
            "La media fue 10,2 ± 2,1 (n=500) frente a 10,4 ± 2,0 (n=500), p = 0,02."
        )
    }
    tt = run_table_text_audit(sections, [table])
    assert tt.clean is False
    assert any(a.type == "percentage_mismatch" for a in tt.alerts)

    eff = run_effect_size_audit(sections, [table])
    assert eff.results
    assert any(r.significant_but_trivial for r in eff.results)


def test_forensics_pillow_detects_duplicate_image_across_two_pages(tmp_path: Path) -> None:
    img = Image.new("RGB", (120, 120))
    pixels = img.load()
    assert pixels is not None
    for y in range(120):
        for x in range(120):
            pixels[x, y] = ((x * 2) % 256, (y * 2) % 256, ((x + y) * 3) % 256)
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")
    img_bytes = img_buf.getvalue()

    pdf_path = tmp_path / "dup_images.pdf"
    doc = fitz.open()
    for page_i in range(2):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), f"Page {page_i + 1} microscopy assay results with sample panel.")
        page.insert_image(fitz.Rect(72, 120, 250, 300), stream=img_bytes)
    doc.save(pdf_path)
    doc.close()

    audit = run_forensic_audit(pdf_path)
    assert any(a.type == "duplicate_image" for a in audit.alerts)


def test_xlsx_and_semicolon_csv_supplements_parsed_cleanly(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "cohort.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Patients"
    ws.append(["patient_id", "age", "score"])
    for i in range(1, 21):
        ws.append([i, 40 + i, round(0.5 + i * 0.01, 2)])
    wb.save(xlsx_path)

    csv_path = tmp_path / "european.csv"
    csv_path.write_text("id;age;group\n1;45;A\n2;50;B\n3;55;A\n", encoding="utf-8")

    claim_n20 = ExtractedClaim(
        claim_id="claim_1",
        text="We evaluated N=20 patients in the validation cohort.",
        claim_type=ClaimType.OWN_FINDING,
        source_span=TextSpan(quote="We evaluated N=20 patients in the validation cohort."),
    )

    profiles = profile_datasets([xlsx_path, csv_path])
    assert len(profiles) == 2
    assert profiles[0].error is None
    assert profiles[0].row_count == 20
    assert profiles[1].row_count == 3
    assert profiles[1].column_count == 3

    artifacts, check = analyze_supplements([xlsx_path, csv_path], [claim_n20], language="es")
    assert len(artifacts) == 2
    assert artifacts[0].file_type == "xlsx"
    assert artifacts[0].line_count == 21
    assert any("N=20" in item.item for item in check.verified)
    assert not any("requiere openpyxl" in item.details for item in check.could_not_be_run)


def test_grounding_flags_missing_bbox_hallucination_and_relocates_coords() -> None:
    pages_text = {
        1: "Introduction: Background on clinical diagnostics.",
        2: "Methods: Prospective multi-center study design.",
        3: "Results: Biomarker sensitivity reached 96.4% across 412 participants.",
    }
    parsed_doc = ParsedDocument(
        title="Diagnostics Study",
        full_text="\n".join(pages_text.values()),
        blocks=[
            ParsedBlock(
                block_id="p1_b0",
                text=pages_text[1],
                section="Introduction",
                bbox=BoundingBox(page=1, x0=50, y0=100, x1=400, y1=130, page_width=600, page_height=800),
            ),
            ParsedBlock(
                block_id="p3_b0",
                text=pages_text[3],
                section="Results",
                bbox=BoundingBox(page=3, x0=72, y0=420, x1=510, y1=465, page_width=600, page_height=800),
            ),
        ],
        page_count=3,
    )

    c_shifted = ExtractedClaim(
        claim_id="claim_1",
        text="Biomarker sensitivity reached 96.4% across 412 participants.",
        claim_type=ClaimType.OWN_FINDING,
        source_span=TextSpan(
            quote="Biomarker sensitivity reached 96.4% across 412 participants.",
            section="Results",
            bbox=BoundingBox(page=1, x0=10, y0=10, x1=100, y1=20, page_width=600, page_height=800),
        ),
    )
    c_hallucinated = ExtractedClaim(
        claim_id="claim_2",
        text="Laser beams eliminated diabetes in 99.9% of mice overnight.",
        claim_type=ClaimType.OWN_FINDING,
        source_span=TextSpan(
            quote="Laser beams eliminated diabetes in 99.9% of mice overnight.",
            section="Results",
            bbox=None,
        ),
    )

    review = ReviewResult(
        review_id="rev_grounding_fix",
        root_paper=PaperMetadata(paper_id="paper_root", title="Diagnostics Study"),
        claims=[c_shifted, c_hallucinated],
    )

    audit = run_grounding_check(review, pages_text, parsed_doc=parsed_doc)
    assert audit.checked_references == 2
    assert audit.autocorrected_count == 1
    assert audit.unverified_count == 1
    assert audit.clean is False

    assert c_shifted.source_span.bbox is not None
    assert c_shifted.source_span.bbox.page == 3
    assert c_shifted.source_span.bbox.y0 == 420
    assert c_shifted.source_span.bbox.x1 == 510

    assert any(i.type == "quote_not_found" and i.target == "claim_2" for i in audit.issues)


def test_pdf_parser_filters_running_headers_fixes_noisy_meta_and_splits_apa(tmp_path: Path) -> None:
    pdf_path = tmp_path / "hardened.pdf"
    doc = fitz.open()
    doc.set_metadata({"title": "Manuscript"})

    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 40), "Journal of Synthetic Audits 2026", fontsize=9)
    p1.insert_text((72, 110), "Deep Biomarker Verification in Clinical Trials", fontsize=18)
    p1.insert_text((72, 180), "Abstract\nWe evaluate a prospective diagnostic assay in 200 patients.", fontsize=11)
    p1.insert_text((290, 810), "1", fontsize=9)

    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 40), "Journal of Synthetic Audits 2026", fontsize=9)
    p2.insert_text((72, 120), "1. Results\nAccuracy reached 91.5% across both hospital sites.", fontsize=11)
    p2.insert_text((290, 810), "2", fontsize=9)

    p3 = doc.new_page(width=595, height=842)
    p3.insert_text((72, 40), "Journal of Synthetic Audits 2026", fontsize=9)
    p3.insert_text(
        (72, 120),
        "References\n"
        "Garcia, M. (2021). Early biomarker screening in oncology. Clinical Review, 12(3), 45-59.\n"
        "Smith, J. & Lee, K. (2022). Multi-center validation standards. MedJ, 8(1), 10-22.",
        fontsize=10,
    )
    p3.insert_text((290, 810), "3", fontsize=9)

    doc.save(pdf_path)
    doc.close()

    parsed = PDFParser().parse(pdf_path)
    assert parsed.title == "Deep Biomarker Verification in Clinical Trials"
    assert "Journal of Synthetic Audits 2026" not in parsed.full_text
    assert parsed.is_scanned is False
    assert len(parsed.references) == 2
    assert any("Garcia" in r.raw_text for r in parsed.references)
    assert any("Smith" in r.raw_text for r in parsed.references)


def test_pdf_parser_line_level_bbox_separates_sentences_in_same_paragraph(tmp_path: Path) -> None:
    """Two claims from the same multi-line paragraph must get distinct, non-identical line bboxes."""
    pdf_path = tmp_path / "paragraph_lines.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    paragraph = (
        "Recently, the reviewers identified errors in approximately 20% of citations.\n"
        "The manuscript had 145 references that were cited 172 times in total.\n"
        "The most com-\n"
        "mon error was incorrect citation information (n=9) in the audit.\n"
        "Followed by unjustified extrapolation of conclusions (n=6) overall."
    )
    page.insert_text((60, 100), paragraph, fontsize=11)
    doc.save(pdf_path)
    doc.close()

    parsed = PDFParser().parse(pdf_path)
    b1 = locate_quote_bbox(parsed, "reviewers identified errors in approximately 20% of citations.")
    b2 = locate_quote_bbox(parsed, "The most common error was incorrect citation information (n=9)")
    b3 = locate_quote_bbox(parsed, "unjustified extrapolation of conclusions (n=6)")

    assert b1 is not None and b2 is not None and b3 is not None
    assert b1.y0 < b2.y0 < b3.y0
    assert (b1.y1 - b1.y0) < 30.0
    assert (b2.y1 - b2.y0) < 40.0
    assert (b3.y1 - b3.y0) < 30.0


def test_pdf_parser_detects_scanned_image_only_pdf(tmp_path: Path) -> None:
    img = Image.new("RGB", (200, 200), color=(240, 240, 240))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw_img = buf.getvalue()

    pdf_path = tmp_path / "scanned.pdf"
    doc = fitz.open()
    for _ in range(2):
        page = doc.new_page(width=595, height=842)
        page.insert_image(fitz.Rect(50, 50, 500, 750), stream=raw_img)
    doc.save(pdf_path)
    doc.close()

    parsed = PDFParser().parse(pdf_path)
    assert parsed.is_scanned is True


@pytest.mark.asyncio
async def test_claim_extractor_chunks_long_manuscript_and_deduplicates() -> None:
    long_results = "\n\n".join(
        f"Paragraph {i}: Experiment {i} achieved accuracy of {80 + (i % 15)}.2% on dataset D{i}."
        for i in range(240)
    )
    long_discussion = "\n\n".join(
        f"Discussion point {i}: Sensitivity analysis {i} confirmed robustness across subgroups."
        for i in range(180)
    )
    tables = [
        ParsedTable(
            page=i + 1,
            markdown=f"| Metric | Value |\n| --- | --- |\n| M{i} | {90 + i}% |",
            bbox=BoundingBox(page=i + 1, x0=10, y0=10, x1=200, y1=100, page_width=600, page_height=800),
        )
        for i in range(6)
    ]
    doc = ParsedDocument(
        title="Long Multi-Center Benchmark",
        full_text=f"{long_results}\n\n{long_discussion}",
        sections={
            "Abstract": "We evaluate 240 experimental settings across multiple cohorts.",
            "Results": long_results,
            "Discussion": long_discussion,
        },
        tables=tables,
        page_count=25,
    )

    chunks = build_extraction_chunks(doc, max_chars=12000, max_chunks=3, max_tables=6)
    assert len(chunks) >= 2
    assert any("[Tabla 5" in ch or "[Tabla 6" in ch for ch in chunks)

    class _FakeLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def generate_structured(self, *, system_prompt: str, user_prompt: str, response_model: Any, **kwargs: Any) -> Any:
            self.calls += 1
            if self.calls == 1:
                return ClaimExtractionResponse(
                    claims=[
                        _RawExtractedClaim(
                            text="Experiment 1 achieved 81.2% accuracy on dataset D1.",
                            claim_type=ClaimType.OWN_FINDING,
                            quote="Experiment 1 achieved accuracy of 81.2% on dataset D1.",
                            section="Results",
                        ),
                        _RawExtractedClaim(
                            text="Experiment 2 achieved 82.2% accuracy on dataset D2.",
                            claim_type=ClaimType.OWN_FINDING,
                            quote="Experiment 2 achieved accuracy of 82.2% on dataset D2.",
                            section="Results",
                        ),
                    ]
                )
            return ClaimExtractionResponse(
                claims=[
                    _RawExtractedClaim(
                        text="Experiment 1 achieved 81.2% accuracy on dataset D1.",
                        claim_type=ClaimType.OWN_FINDING,
                        quote="Experiment 1 achieved accuracy of 81.2% on dataset D1.",
                        section="Results",
                    ),
                    _RawExtractedClaim(
                        text="Sensitivity analysis 5 confirmed robustness across subgroups.",
                        claim_type=ClaimType.OWN_FINDING,
                        quote="Sensitivity analysis 5 confirmed robustness across subgroups.",
                        section="Discussion",
                    ),
                ]
            )

    fake_llm = _FakeLLM()
    extractor = ClaimExtractor(client=fake_llm, max_claims=5)  # type: ignore[arg-type]
    claims = await extractor.extract(doc)
    assert fake_llm.calls >= 2
    assert len(claims) == 3
    assert [c.claim_id for c in claims] == ["claim_1", "claim_2", "claim_3"]


def test_retraction_doi_extraction_supports_up_to_60_dois() -> None:
    assert _MAX_DOIS_PER_PAPER == 60
    text = "\n".join(f"Ref {i}: https://doi.org/10.1000/paper.{i}" for i in range(1, 55))
    dois = extract_dois_from_text(text)
    assert len(dois) == 54


@pytest.mark.asyncio
async def test_claim_extractor_repairs_translated_quotes_for_pdf_highlights() -> None:
    """When an LLM translates quotes from an English PDF into Spanish, the repair pass restores verbatim quotes + bbox."""
    eng_block = ParsedBlock(
        block_id="p2_b3",
        text=(
            "Recently, while internally reviewing one of our manuscripts, "
            "the GAF reviewers identified errors in approximately 20% of the citations."
        ),
        section="Introduction",
        bbox=BoundingBox(page=2, x0=48.0, y0=70.0, x1=290.0, y1=180.0, page_width=595.0, page_height=842.0),
    )
    doc = ParsedDocument(
        title="Citation Errors in Scientific Research",
        full_text=eng_block.text,
        sections={"Introduction": eng_block.text},
        blocks=[eng_block],
        page_count=2,
    )

    class _TranslatingLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def generate_structured(
            self, *, system_prompt: str, user_prompt: str, response_model: Any, **kwargs: Any
        ) -> Any:
            self.calls += 1
            if response_model is ClaimExtractionResponse:
                return ClaimExtractionResponse(
                    claims=[
                        _RawExtractedClaim(
                            text="Los revisores del GAF detectaron errores en ~20% de las citas.",
                            claim_type=ClaimType.OWN_FINDING,
                            quote="los revisores del GAF identificaron errores en aproximadamente 20% de las citas",
                            section="Introduction",
                        ),
                        _RawExtractedClaim(
                            text="Afirmación inventada no presente en el artículo.",
                            claim_type=ClaimType.OWN_FINDING,
                            quote="una frase completamente inexistente en este manuscrito",
                            section="Introduction",
                        ),
                    ]
                )
            if response_model is _QuoteRepairResponse:
                return _QuoteRepairResponse(
                    repairs=[
                        _RepairedQuoteItem(
                            claim_id="claim_1",
                            block_id="p2_b3",
                            verbatim_quote="the GAF reviewers identified errors in approximately 20% of the citations.",
                        ),
                        _RepairedQuoteItem(
                            claim_id="claim_2",
                            block_id=None,
                            verbatim_quote=None,
                        ),
                    ]
                )
            raise AssertionError(f"Unexpected response_model: {response_model}")

    llm = _TranslatingLLM()
    extractor = ClaimExtractor(client=llm, max_claims=4)  # type: ignore[arg-type]
    claims = await extractor.extract(doc)

    assert llm.calls == 2
    assert len(claims) == 2
    assert claims[0].source_span.bbox is not None
    assert claims[0].source_span.bbox.page == 2
    assert claims[0].source_span.bbox.y0 == 70.0
    assert "GAF reviewers identified errors" in claims[0].source_span.quote
    assert claims[1].source_span.bbox is None


@pytest.mark.asyncio
async def test_red_team_includes_introduction_and_ignores_missing_excerpt_downgrades() -> None:
    from app.domain.enums import DriftSeverity, RubricVerdict, Verdict
    from app.domain.schemas import EvidenceVerdict
    from app.reporting.dossier_builder import (
        _RedTeamAuditOutput,
        _RedTeamClaimDowngrade,
        build_review_dossier,
        red_team_review_result,
    )

    intro_text = "The GAF reviewers identified errors in approximately 20% of citations across 145 references."
    intro_block = ParsedBlock(
        block_id="p2_b0",
        text=intro_text,
        section="Introduction",
        bbox=BoundingBox(page=2, x0=50, y0=70, x1=290, y1=120, page_width=595, page_height=842),
    )
    parsed_doc = ParsedDocument(
        title="Citation Errors Study",
        full_text=intro_text,
        sections={"Introduction": intro_text},
        blocks=[intro_block],
        page_count=2,
    )
    claim = ExtractedClaim(
        claim_id="claim_1",
        text="GAF reviewers found ~20% citation errors.",
        claim_type=ClaimType.OWN_FINDING,
        source_span=TextSpan(quote=intro_text, section="Introduction", bbox=intro_block.bbox),
    )
    verdict = EvidenceVerdict(
        claim_id="claim_1",
        verdict=Verdict.SUPPORTED,
        confidence=0.95,
        drift_severity=DriftSeverity.NONE,
        summary="Fully supported internally.",
        source_quote=intro_text,
    )
    review = ReviewResult(
        review_id="rev_rt",
        root_paper=PaperMetadata(paper_id="paper_rt", title="Citation Errors Study"),
        claims=[claim],
        verdicts=[verdict],
        overall_fidelity_score=100.0,
    )
    review.dossier = build_review_dossier(review, language="es")

    captured_prompts: list[str] = []

    class _StubRedTeamLLM:
        async def generate_structured(
            self, *, system_prompt: str, user_prompt: str, response_model: Any, **kwargs: Any
        ) -> Any:
            captured_prompts.append(user_prompt)
            return _RedTeamAuditOutput(
                reasoning_steps=["Checked excerpt"],
                downgrades=[
                    _RedTeamClaimDowngrade(
                        claim_id="claim_1",
                        new_verdict=RubricVerdict.NOT_SUPPORTED,
                        conflicting_locations="Introduction vs excerpt",
                        documented_problem="El dato del 20% no aparece en el texto provisto.",
                        author_question="Confirm source.",
                    )
                ],
            )

    updated = await red_team_review_result(
        review,
        parsed_doc=parsed_doc,
        client=_StubRedTeamLLM(),  # type: ignore[arg-type]
        language="es",
    )

    assert captured_prompts
    assert "### Introduction" in captured_prompts[0]
    assert "GAF reviewers identified errors" in captured_prompts[0]
    assert updated.verdicts[0].verdict == Verdict.SUPPORTED
    assert updated.overall_fidelity_score == 100.0


@pytest.mark.asyncio
async def test_database_persists_batch_state(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "batches.db")
    await db.init_db()
    payload = '{"batch_id":"batch_abc","status":"completed","total_files":2}'
    await db.save_batch_state("batch_abc", "completed", payload, "2026-12-07T00:00:00+00:00")
    loaded = await db.get_batch_state("batch_abc")
    assert loaded == payload


def test_markdown_report_renders_real_deterministic_counts() -> None:
    from app.domain.enums import ReviewStatus
    from app.effect_size import EffectSizeAudit, EffectSizeResult
    from app.reporting.report_builder import build_markdown_report
    from app.retraction_check import RetractionAudit
    from app.table_text_check import TableTextAudit

    review = ReviewResult(
        review_id="rev_md_counts",
        status=ReviewStatus.COMPLETED,
        root_paper=PaperMetadata(paper_id="paper_counts", title="Deterministic Counts Paper"),
        table_text_audit=TableTextAudit(checked_claims=7, alerts=[], clean=True, summary="OK"),
        effect_size_audit=EffectSizeAudit(
            results=[
                EffectSizeResult(
                    claim_or_location="Results",
                    effect_type="cohens_d",
                    value=0.05,
                    interpretation="trivial",
                    significant_but_trivial=True,
                    detail="Trivial effect with p < 0.05",
                    severity="medium",
                )
            ],
            clean=False,
            summary="1 trivial",
        ),
        retraction_audit=RetractionAudit(checked_dois=14, retracted_count=1, clean=False, summary="1 retracted"),
    )

    md = build_markdown_report(review)
    assert "(7 comparison(s))" in md
    assert "1 computed, 1 statistically significant but trivial" in md
    assert "14 DOI(s) checked, 1 retracted" in md


@pytest.mark.asyncio
async def test_scanned_image_only_pdf_produces_completed_cannot_be_assessed_dossier(tmp_path: Path) -> None:
    from PIL import Image
    from app.domain.enums import ReviewStatus
    from app.orchestration.event_bus import EventBus
    from app.orchestration.pipeline import run_review_pipeline

    img_path = tmp_path / "scan_page.png"
    Image.new("RGB", (200, 200), color=(240, 240, 240)).save(img_path)

    pdf_path = tmp_path / "scanned_only.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(fitz.Rect(50, 50, 400, 400), filename=str(img_path))
    doc.save(pdf_path)
    doc.close()

    test_db = Database(db_path=tmp_path / "scan_test.db")
    await test_db.init_db()

    result = await run_review_pipeline(
        review_id="rev_scan_ok",
        pdf_path=pdf_path,
        language="en",
        database=test_db,
        bus=EventBus(),
    )

    assert result.status == ReviewStatus.COMPLETED
    assert result.error is None
    assert result.dossier is not None
    assert "Cannot be assessed" in result.dossier.summary
    assert any("Cannot be assessed" in m for m in result.dossier.reporting_gaps.missing_information)
