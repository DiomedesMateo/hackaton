"""Unit tests for post-check anti-hallucination grounding verification."""

from __future__ import annotations

from app.domain.enums import ClaimType, ConfidenceLevel, RecommendationDecision, RubricVerdict
from app.domain.schemas import (
    BoundingBox,
    DataAndCodeCheck,
    DataCodeCheckItem,
    DossierEvidenceCheck,
    EditorialRecommendation,
    EvidenceLocationCitation,
    ExtractedClaim,
    PaperMetadata,
    ReviewDossier,
    ReviewResult,
    TextSpan,
)
from app.grounding import run_grounding_check


def _make_claim(claim_id: str, quote: str, page: int) -> ExtractedClaim:
    return ExtractedClaim(
        claim_id=claim_id,
        text=quote,
        claim_type=ClaimType.OWN_FINDING,
        source_span=TextSpan(
            quote=quote,
            section="Results",
            bbox=BoundingBox(
                page=page,
                x0=10,
                y0=10,
                x1=200,
                y1=30,
                page_width=600,
                page_height=800,
            ),
        ),
    )


def test_grounding_exact_autocorrect_missing_and_line_out_of_range() -> None:
    pages_text = {
        1: "Introduction: We present a novel biomarker assay for early detection.",
        2: "Methods: A total of 120 patients were enrolled across three centers.",
        3: "Results: Overall accuracy reached 94.2% with specificity of 96.1% on the validation cohort.",
    }

    c_exact = _make_claim(
        "claim_1",
        "We present a novel biomarker assay for early detection.",
        page=1,
    )
    c_shifted = _make_claim(
        "claim_2",
        "Overall accuracy reached 94.2% with specificity of 96.1% on the validation cohort.",
        page=1,
    )
    c_invented = _make_claim(
        "claim_3",
        "Quantum entanglement cured 100% of metastatic tumors in zero days.",
        page=2,
    )

    root = PaperMetadata(paper_id="paper_root", title="Biomarker Study")
    dossier = ReviewDossier(
        summary="Summary",
        main_claims=[c_exact.text, c_shifted.text, c_invented.text],
        evidence_check=[
            DossierEvidenceCheck(
                claim_number=2,
                claim_id="claim_2",
                claim_text=c_shifted.text,
                verdict=RubricVerdict.SUPPORTED,
                rationale="Matches results.",
                citations=[
                    EvidenceLocationCitation(
                        paper_id="paper_root",
                        section="Results",
                        page=1,
                        quote=c_shifted.source_span.quote,
                    )
                ],
            )
        ],
        data_and_code_check=DataAndCodeCheck(
            verified=[
                DataCodeCheckItem(
                    item="Metric check",
                    location="script.py:999",
                    details="Checked line script.py:999",
                )
            ]
        ),
        recommendation=EditorialRecommendation(
            decision=RecommendationDecision.MINOR_REVISION,
            confidence_level=ConfidenceLevel.MEDIUM,
            confidence_percent=70,
            justification="Needs checks.",
        ),
    )

    review = ReviewResult(
        review_id="rev_test",
        root_paper=root,
        claims=[c_exact, c_shifted, c_invented],
        dossier=dossier,
    )

    audit = run_grounding_check(review, pages_text, {"script.py": 45})

    assert audit.checked_references == 4
    assert audit.verified_count == 1
    assert audit.autocorrected_count == 1
    assert audit.unverified_count == 2
    assert audit.clean is False

    assert c_shifted.source_span.bbox is not None
    assert c_shifted.source_span.bbox.page == 3
    assert dossier.evidence_check[0].citations[0].page == 3

    issue_types = {i.type for i in audit.issues}
    assert "page_autocorrected" in issue_types
    assert "quote_not_found" in issue_types
    assert "line_out_of_range" in issue_types


def test_grounding_downgrades_supported_claim_with_unverified_quote() -> None:
    pages_text = {
        1: "Abstract: This study evaluates a standard baseline protocol on 50 samples.",
    }
    c_fake = _make_claim(
        "claim_fake",
        "Our algorithm achieved 99.9% zero-shot accuracy across all benchmarks.",
        page=1,
    )
    root = PaperMetadata(paper_id="paper_root", title="Baseline Study")
    dossier = ReviewDossier(
        summary="Summary",
        main_claims=[c_fake.text],
        evidence_check=[
            DossierEvidenceCheck(
                claim_number=1,
                claim_id="claim_fake",
                claim_text=c_fake.text,
                verdict=RubricVerdict.SUPPORTED,
                rationale="Matches abstract.",
                citations=[
                    EvidenceLocationCitation(
                        paper_id="paper_root",
                        section="Abstract",
                        page=1,
                        quote=c_fake.source_span.quote,
                    )
                ],
            )
        ],
        recommendation=EditorialRecommendation(
            decision=RecommendationDecision.ACCEPT,
            confidence_level=ConfidenceLevel.HIGH,
            confidence_percent=90,
            justification="Solid.",
        ),
    )
    review = ReviewResult(
        review_id="rev_fake",
        root_paper=root,
        claims=[c_fake],
        dossier=dossier,
    )

    audit = run_grounding_check(review, pages_text)

    assert audit.clean is False
    assert audit.unverified_count == 1
    assert dossier.evidence_check[0].verdict == RubricVerdict.CANNOT_BE_ASSESSED
    assert dossier.evidence_check[0].citations[0].quote.startswith("[UNVERIFIED QUOTE]")
    assert "could not be verified in the PDF" in dossier.evidence_check[0].rationale

