"""End-to-end tests for the SciTrace multi-hop pipeline, SSE EventBus, and FastAPI routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional, TypeVar

import httpx
import pymupdf as fitz
import pytest
from httpx import ASGITransport
from pydantic import BaseModel

from app.connectors.arxiv import ArxivConnector
from app.connectors.openalex import OpenAlexConnector
from app.domain.enums import (
    ClaimType,
    DriftSeverity,
    NodeStatus,
    ReviewStatus,
    SourceRole,
    Verdict,
)
from app.domain.schemas import PaperMetadata, ReviewResult
from app.extraction.claim_extractor import ClaimExtractionResponse, ClaimExtractor
from app.ingestion.pdf_parser import PDFParser
from app.llm.client import LLMClient
from app.main import app
from app.orchestration import event_bus as bus_module
from app.orchestration.event_bus import EventBus
from app.orchestration.pipeline import run_review_pipeline
from app.storage import database as db_module
from app.storage.database import Database
from app.tracing.source_classifier import SourceClassification, SourceClassifier
from app.tracing.tracer import CitationTracer
from app.verification.drift_analyzer import DriftAnalyzer, _DriftAnalysisResponse
from app.verification.verifier import EvidenceVerifier, _LLMVerificationOutput

T = TypeVar("T", bound=BaseModel)


def _create_pdf(path: Path, lines: list[str]) -> Path:
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    y = 60.0
    for idx, line in enumerate(lines):
        fontsize = 16 if idx == 0 else 10.5
        rect = fitz.Rect(54, y, 558, y + 70)
        page.insert_textbox(rect, line, fontsize=fontsize, fontname="helv")
        y += 42 if idx == 0 else 56
        if y > 710:
            page = doc.new_page(width=612, height=792)
            y = 60.0
    doc.save(path)
    doc.close()
    return path


class _FakeOpenAlex(OpenAlexConnector):
    def __init__(self, papers_by_doi: dict[str, PaperMetadata], pdfs_by_id: dict[str, Path]) -> None:
        self._by_doi = {k.lower(): v for k, v in papers_by_doi.items()}
        self._pdfs = pdfs_by_id

    async def get_by_doi(self, doi: str) -> Optional[PaperMetadata]:
        return self._by_doi.get(doi.strip().lower())

    async def get_by_openalex_id(self, openalex_id: str) -> Optional[PaperMetadata]:
        for paper in self._by_doi.values():
            if paper.openalex_id == openalex_id:
                return paper
        return None

    async def search_by_title(self, query: str, limit: int = 3) -> list[PaperMetadata]:
        q = query.lower()
        return [p for p in self._by_doi.values() if any(tok in p.title.lower() for tok in q.split() if len(tok) > 4)][
            :limit
        ]

    async def get_referenced_works(self, openalex_id: str, limit: int = 25) -> list[PaperMetadata]:
        return []

    async def download_oa_pdf(self, paper: PaperMetadata) -> Optional[Path]:
        return self._pdfs.get(paper.paper_id)


class _FakeArxiv(ArxivConnector):
    async def get_metadata(self, arxiv_id: str) -> Optional[PaperMetadata]:
        return None

    async def download_pdf(self, arxiv_id: str) -> Optional[Path]:
        return None


class _FakeLLMClient(LLMClient):
    """Deterministic structured LLM mock covering extraction, classification, verification, and drift."""

    def __init__(self) -> None:
        super().__init__(api_key="test-key")
        self.calls: list[str] = []

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        use_strong_model: bool = False,
        max_retries: int = 2,
    ) -> T:
        self.calls.append(response_model.__name__)

        if response_model is ClaimExtractionResponse:
            payload: dict[str, Any] = {
                "claims": [
                    {
                        "text": "Our protocol improved memory recall scores by 18% across 240 adult participants.",
                        "claim_type": ClaimType.OWN_FINDING.value,
                        "quote": "Our randomized trial of 240 adult participants showed an 18% improvement in memory recall scores (p=0.003).",
                        "section": "Results",
                        "cited_ref_labels": [],
                        "metrics": {
                            "sample_size": "N=240",
                            "p_value": "p=0.003",
                            "effect_size": "+18% recall",
                            "confidence_interval": None,
                            "population_or_dataset": "adult participants",
                        },
                    },
                    {
                        "text": "Compound X completely halts cognitive decline in elderly human patients.",
                        "claim_type": ClaimType.CITED_CLAIM.value,
                        "quote": "Previous literature confirms that Compound X completely halts cognitive decline in elderly patients [1].",
                        "section": "Introduction",
                        "cited_ref_labels": ["[1]"],
                        "metrics": None,
                    },
                    {
                        "text": "Daily dosing with Biomarker Z eliminates amyloid plaques within 4 weeks.",
                        "claim_type": ClaimType.CITED_CLAIM.value,
                        "quote": "Biomarker Z has been reported to eliminate amyloid plaques within 4 weeks [2].",
                        "section": "Introduction",
                        "cited_ref_labels": ["[2]"],
                        "metrics": None,
                    },
                    {
                        "text": "Closed-loop stimulation requires calibration from our prior framework.",
                        "claim_type": ClaimType.CITED_CLAIM.value,
                        "quote": "Closed-loop stimulation relies on the calibration framework analyzed in [3].",
                        "section": "Introduction",
                        "cited_ref_labels": ["[3]"],
                        "metrics": None,
                    },
                    {
                        "text": "Proprietary cohort data confirms long-term safety over 10 years.",
                        "claim_type": ClaimType.CITED_CLAIM.value,
                        "quote": "A decade-long proprietary cohort confirmed zero adverse events [4].",
                        "section": "Introduction",
                        "cited_ref_labels": ["[4]"],
                        "metrics": None,
                    },
                ]
            }
            return response_model.model_validate(payload)

        if response_model is SourceClassification:
            if "Narrative Review of Compound X" in user_prompt:
                return response_model.model_validate(
                    {
                        "source_role": SourceRole.BRIDGE_CITATION.value,
                        "is_primary_evidence": False,
                        "reasoning": "Review article relaying a preclinical study cited as [10].",
                        "statement_in_paper": "Compound X substantially slows cognitive decline in aging models [10].",
                        "next_cited_labels": ["[10]"],
                    }
                )
            if "Murine Synaptic Study" in user_prompt:
                return response_model.model_validate(
                    {
                        "source_role": SourceRole.PRIMARY_EMPIRICAL.value,
                        "is_primary_evidence": True,
                        "reasoning": "Original preclinical experiment measuring synaptic markers in n=24 aged mice.",
                        "statement_in_paper": "In aged mice (n=24), Compound X modestly slowed synaptic marker loss (p=0.04).",
                        "next_cited_labels": [],
                    }
                )
            if "Circular Commentary" in user_prompt:
                return response_model.model_validate(
                    {
                        "source_role": SourceRole.BRIDGE_CITATION.value,
                        "is_primary_evidence": False,
                        "reasoning": "Commentary pointing back to the audited paper [9].",
                        "statement_in_paper": "Calibration builds on the root clinical trial [9].",
                        "next_cited_labels": ["[9]"],
                    }
                )
            return response_model.model_validate(
                {
                    "source_role": SourceRole.PRIMARY_EMPIRICAL.value,
                    "is_primary_evidence": True,
                    "reasoning": "Primary empirical report.",
                    "statement_in_paper": "Empirical finding reported.",
                    "next_cited_labels": [],
                }
            )

        if response_model is _LLMVerificationOutput:
            if "CLAIM TYPE: OWN_FINDING" in user_prompt or "TIPO DE AFIRMACIÓN: OWN_FINDING" in user_prompt:
                return response_model.model_validate(
                    {
                        "verdict": Verdict.SUPPORTED.value,
                        "confidence": 0.94,
                        "summary": "Results section directly corroborates the 18% recall improvement in N=240 adults (p=0.003).",
                        "methodology_strength": "Internal Table/Result (Randomized Trial N=240)",
                        "source_quote": "Our randomized trial of 240 adult participants showed an 18% improvement in memory recall scores (p=0.003).",
                        "warnings": [],
                    }
                )
            if "Compound X" in user_prompt:
                return response_model.model_validate(
                    {
                        "verdict": Verdict.OVERGENERALIZED.value,
                        "confidence": 0.91,
                        "summary": "The primary source tested only 24 aged mice and reported modest slowing, not halting decline in elderly humans.",
                        "methodology_strength": "Preclinical animal study (N=24 mice)",
                        "source_quote": "In aged mice (n=24), Compound X modestly slowed synaptic marker loss (p=0.04).",
                        "warnings": ["Salto de especie: estudio preclínico en ratones extrapolado a pacientes humanos."],
                    }
                )
            return response_model.model_validate(
                {
                    "verdict": Verdict.UNVERIFIABLE.value,
                    "confidence": 0.4,
                    "summary": "Evidence could not be independently verified due to circular reference.",
                    "methodology_strength": "Commentary / Circular",
                    "source_quote": None,
                    "warnings": [],
                }
            )

        if response_model is _DriftAnalysisResponse:
            if "Compound X" in user_prompt:
                return response_model.model_validate(
                    {
                        "drift_severity": DriftSeverity.MAJOR_DISTORTION.value,
                        "drift_timeline": [
                            {
                                "hop": 0,
                                "paper_id": "W_ROOT",
                                "paper_title": "Clinical Translation of Neuroprotective Compounds",
                                "year": 2025,
                                "statement_in_paper": "Compound X completely halts cognitive decline in elderly patients.",
                                "hedge_level": "absolute",
                                "distortion_note": "Claim escalated to absolute clinical efficacy in elderly humans.",
                            },
                            {
                                "hop": 1,
                                "paper_id": "W_BRIDGE",
                                "paper_title": "Narrative Review of Compound X",
                                "year": 2021,
                                "statement_in_paper": "Compound X substantially slows cognitive decline in aging models.",
                                "hedge_level": "moderate",
                                "distortion_note": "Dropped explicit murine species limitation and sample size.",
                            },
                            {
                                "hop": 2,
                                "paper_id": "W_PRIMARY",
                                "paper_title": "Murine Synaptic Study of Compound X",
                                "year": 2018,
                                "statement_in_paper": "In aged mice (n=24), Compound X modestly slowed synaptic marker loss (p=0.04).",
                                "hedge_level": "cautious",
                                "distortion_note": "Original cautious preclinical evidence in 24 aged mice.",
                            },
                        ],
                    }
                )
            return response_model.model_validate(
                {
                    "drift_severity": DriftSeverity.NONE.value,
                    "drift_timeline": [],
                }
            )

        raise AssertionError(f"Unexpected response_model requested: {response_model}")


@pytest.mark.asyncio
async def test_end_to_end_multi_hop_pipeline_and_api(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root_pdf = _create_pdf(
        tmp_path / "root.pdf",
        [
            "Clinical Translation of Neuroprotective Compounds",
            "Abstract",
            "We evaluate memory protocols and review neuroprotective compounds in older adults.",
            "Introduction",
            "Previous literature confirms that Compound X completely halts cognitive decline in elderly patients [1].",
            "Biomarker Z has been reported to eliminate amyloid plaques within 4 weeks [2].",
            "Closed-loop stimulation relies on the calibration framework analyzed in [3].",
            "A decade-long proprietary cohort confirmed zero adverse events [4].",
            "Results",
            "Our randomized trial of 240 adult participants showed an 18% improvement in memory recall scores (p=0.003).",
            "References",
            "[1] Bridge A. 2021. Narrative Review of Compound X. doi:10.9999/bridge.2021",
            "[2] Retracted B. 2020. Rapid Plaque Clearance by Biomarker Z. doi:10.9999/retracted.2020",
            "[3] Loop C. 2023. Circular Commentary on Calibration. doi:10.9999/circular.2023",
            "[4] Locked D. 2019. Proprietary Ten-Year Cohort Safety. doi:10.9999/paywall.2019",
        ],
    )

    bridge_pdf = _create_pdf(
        tmp_path / "bridge.pdf",
        [
            "Narrative Review of Compound X",
            "Discussion",
            "Compound X substantially slows cognitive decline in aging models according to preclinical assays [10].",
            "References",
            "[10] Primary E. 2018. Murine Synaptic Study of Compound X. doi:10.9999/primary.2018",
        ],
    )

    primary_pdf = _create_pdf(
        tmp_path / "primary.pdf",
        [
            "Murine Synaptic Study of Compound X",
            "Results",
            "In aged mice (n=24), Compound X modestly slowed synaptic marker loss (p=0.04) with no human testing.",
        ],
    )

    circular_pdf = _create_pdf(
        tmp_path / "circular.pdf",
        [
            "Circular Commentary on Calibration",
            "Discussion",
            "Closed-loop stimulation calibration builds directly on the root clinical trial [9].",
            "References",
            "[9] Root Author. 2025. Clinical Translation of Neuroprotective Compounds. doi:10.9999/root.2025",
        ],
    )

    root_meta = PaperMetadata(
        paper_id="W_ROOT",
        title="Clinical Translation of Neuroprotective Compounds",
        authors=["Dr. Root"],
        year=2025,
        doi="10.9999/root.2025",
        openalex_id="W_ROOT",
        source_role=SourceRole.PRIMARY_EMPIRICAL,
    )
    bridge_meta = PaperMetadata(
        paper_id="W_BRIDGE",
        title="Narrative Review of Compound X",
        authors=["Dr. Bridge"],
        year=2021,
        doi="10.9999/bridge.2021",
        openalex_id="W_BRIDGE",
        source_role=SourceRole.SECONDARY_REVIEW,
    )
    primary_meta = PaperMetadata(
        paper_id="W_PRIMARY",
        title="Murine Synaptic Study of Compound X",
        authors=["Dr. Primary"],
        year=2018,
        doi="10.9999/primary.2018",
        openalex_id="W_PRIMARY",
        source_role=SourceRole.PRIMARY_EMPIRICAL,
    )
    retracted_meta = PaperMetadata(
        paper_id="W_RETRACTED",
        title="Rapid Plaque Clearance by Biomarker Z",
        authors=["Dr. Fraud"],
        year=2020,
        doi="10.9999/retracted.2020",
        openalex_id="W_RETRACTED",
        abstract="This article was retracted due to image manipulation in Figure 3.",
        is_retracted=True,
        source_role=SourceRole.PRIMARY_EMPIRICAL,
    )
    circular_meta = PaperMetadata(
        paper_id="W_CIRCULAR",
        title="Circular Commentary on Calibration",
        authors=["Dr. Loop"],
        year=2023,
        doi="10.9999/circular.2023",
        openalex_id="W_CIRCULAR",
        source_role=SourceRole.BRIDGE_CITATION,
    )
    paywall_meta = PaperMetadata(
        paper_id="W_PAYWALL",
        title="Proprietary Ten-Year Cohort Safety",
        authors=["Dr. Locked"],
        year=2019,
        doi="10.9999/paywall.2019",
        openalex_id="W_PAYWALL",
        abstract=None,
        source_role=SourceRole.UNKNOWN,
    )

    fake_openalex = _FakeOpenAlex(
        papers_by_doi={
            "10.9999/root.2025": root_meta,
            "10.9999/bridge.2021": bridge_meta,
            "10.9999/primary.2018": primary_meta,
            "10.9999/retracted.2020": retracted_meta,
            "10.9999/circular.2023": circular_meta,
            "10.9999/paywall.2019": paywall_meta,
        },
        pdfs_by_id={
            "W_ROOT": root_pdf,
            "W_BRIDGE": bridge_pdf,
            "W_PRIMARY": primary_pdf,
            "W_CIRCULAR": circular_pdf,
        },
    )
    fake_arxiv = _FakeArxiv()
    fake_llm = _FakeLLMClient()

    test_db = Database(db_path=tmp_path / "test_scitrace.db")
    await test_db.init_db()
    test_bus = EventBus()

    monkeypatch.setattr(db_module, "db", test_db)
    monkeypatch.setattr(bus_module, "event_bus", test_bus)

    parser = PDFParser()
    extractor = ClaimExtractor(client=fake_llm, max_claims=8)
    classifier = SourceClassifier(client=fake_llm)
    tracer = CitationTracer(
        openalex=fake_openalex,
        arxiv=fake_arxiv,
        parser=parser,
        classifier=classifier,
        bus=test_bus,
        max_hops=2,
    )
    analyzer = DriftAnalyzer(client=fake_llm)
    verifier = EvidenceVerifier(client=fake_llm, analyzer=analyzer)

    review_id = "rev_e2e_001"
    result = await run_review_pipeline(
        review_id=review_id,
        doi="10.9999/root.2025",
        database=test_db,
        bus=test_bus,
        parser=parser,
        openalex=fake_openalex,
        arxiv=fake_arxiv,
        extractor=extractor,
        tracer=tracer,
        verifier=verifier,
    )

    assert result.status == ReviewStatus.COMPLETED
    assert result.error is None
    assert result.root_paper is not None and result.root_paper.paper_id == "W_ROOT"
    assert len(result.claims) == 5
    assert len(result.verdicts) == 5
    assert result.overall_fidelity_score is not None and 0.0 <= result.overall_fidelity_score <= 100.0

    verdicts_by_id = {v.claim_id: v for v in result.verdicts}

    assert verdicts_by_id["claim_1"].verdict == Verdict.SUPPORTED

    v2 = verdicts_by_id["claim_2"]
    assert v2.verdict == Verdict.OVERGENERALIZED
    assert v2.drift_severity == DriftSeverity.MAJOR_DISTORTION
    assert len(v2.drift_timeline) == 3
    assert [step.hop for step in v2.drift_timeline] == [0, 1, 2]
    assert v2.primary_paper_id == "W_PRIMARY"

    v3 = verdicts_by_id["claim_3"]
    assert v3.verdict == Verdict.RETRACTED
    assert any("retract" in w.lower() for w in v3.warnings)

    edge_relations = {e.data.get("relation") for e in result.graph.edges}
    assert "circular" in edge_relations

    v5 = verdicts_by_id["claim_5"]
    assert v5.verdict == Verdict.UNVERIFIABLE
    node_statuses = {n.id: n.data.get("status") for n in result.graph.nodes}
    assert node_statuses.get("W_PAYWALL") == NodeStatus.PAYWALL_BLOCKED.value
    assert node_statuses.get("W_RETRACTED") == NodeStatus.RETRACTED.value

    assert len(result.graph.nodes) >= 5
    assert all(node.position is not None for node in result.graph.nodes)
    hop_by_id = {n.id: n.data.get("hop") for n in result.graph.nodes}
    assert hop_by_id["W_ROOT"] == 0
    assert hop_by_id["W_BRIDGE"] == 1
    assert hop_by_id["W_PRIMARY"] == 2

    history = test_bus.get_history(review_id)
    recorded_stages = [ev.stage for ev in history]
    for required_stage in (
        ReviewStatus.PARSING,
        ReviewStatus.EXTRACTING,
        ReviewStatus.TRACING,
        ReviewStatus.VERIFYING,
        ReviewStatus.COMPLETED,
    ):
        assert required_stage in recorded_stages
    assert test_bus.is_closed(review_id)

    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        health_resp = await client.get("/api/health")
        assert health_resp.status_code == 200
        assert health_resp.json()["status"] == "ok"

        list_resp = await client.get("/api/reviews")
        assert list_resp.status_code == 200
        assert any(item["review_id"] == review_id for item in list_resp.json())

        detail_resp = await client.get(f"/api/reviews/{review_id}")
        assert detail_resp.status_code == 200
        api_review = ReviewResult.model_validate(detail_resp.json())
        assert api_review.status == ReviewStatus.COMPLETED
        assert len(api_review.graph.nodes) == len(result.graph.nodes)

        pdf_resp = await client.get(f"/api/reviews/{review_id}/pdf")
        assert pdf_resp.status_code == 200
        assert pdf_resp.headers["content-type"] == "application/pdf"
        assert pdf_resp.content.startswith(b"%PDF")

        md_resp = await client.get(f"/api/reviews/{review_id}/export?format=md")
        assert md_resp.status_code == 200
        assert "OVERGENERALIZED" in md_resp.text
        assert "RETRACTED" in md_resp.text
        assert "Hop 2" in md_resp.text

        json_resp = await client.get(f"/api/reviews/{review_id}/export?format=json")
        assert json_resp.status_code == 200
        exported_json = json_resp.json()
        assert exported_json["summary"]["total_claims"] == 5
        assert exported_json["summary"]["verdict_counts"]["RETRACTED"] == 1

        sse_resp = await client.get(f"/api/reviews/{review_id}/stream")
        assert sse_resp.status_code == 200
        assert "COMPLETED" in sse_resp.text


@pytest.mark.asyncio
async def test_post_reviews_validation_and_pdf_upload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify POST /api/reviews accepts PDF multipart uploads and rejects empty requests."""
    from app.routes import reviews as reviews_route_module

    test_db = Database(db_path=tmp_path / "test_upload.db")
    await test_db.init_db()
    monkeypatch.setattr(db_module, "db", test_db)

    scheduled: list[dict[str, Any]] = []

    async def _noop_pipeline(**kwargs: Any) -> None:
        scheduled.append(kwargs)

    monkeypatch.setattr(reviews_route_module, "run_review_pipeline", _noop_pipeline)

    pdf_file = _create_pdf(tmp_path / "sample_upload.pdf", ["Sample Upload Paper", "Abstract", "Hello world."])

    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        bad_resp = await client.post("/api/reviews")
        assert bad_resp.status_code == 400

        files = {"file": ("sample_upload.pdf", pdf_file.read_bytes(), "application/pdf")}
        ok_resp = await client.post("/api/reviews", files=files)
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["status"] == ReviewStatus.PENDING.value
        assert body["review_id"].startswith("rev_")
        assert len(scheduled) == 1
        assert scheduled[0]["review_id"] == body["review_id"]
        assert scheduled[0]["pdf_path"] is not None


@pytest.mark.asyncio
async def test_llm_exponential_backoff_and_fallback_model() -> None:
    """Verify LLMClient retries transient 503/timeout errors and falls back to fallback_model."""
    from types import SimpleNamespace

    from openai import APITimeoutError, InternalServerError

    from app.domain.schemas import EvidenceVerdict

    attempted_models: list[str] = []

    class _FlakyCompletions:
        async def create(self, **kwargs: Any):
            model = kwargs["model"]
            attempted_models.append(model)
            if model == "gemini-2.5-pro":
                req = httpx.Request("POST", "https://example.test/v1/chat/completions")
                raise APITimeoutError(request=req)
            if model == "gemini-2.5-flash":
                req = httpx.Request("POST", "https://example.test/v1/chat/completions")
                resp = httpx.Response(503, request=req)
                raise InternalServerError("Service Unavailable", response=resp, body=None)
            content = (
                '{"claim_id": "c1", "verdict": "SUPPORTED", "confidence": 0.9, '
                '"drift_severity": "NONE", "summary": "Recovered via fallback model."}'
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
            )

    fake_openai = SimpleNamespace(chat=SimpleNamespace(completions=_FlakyCompletions()))
    client = LLMClient(
        api_key="test-key",
        model="gemini-2.5-flash",
        strong_model="gemini-2.5-pro",
        fallback_model="gemini-flash-latest",
        backoff_delays=(0.0, 0.0, 0.0),
        client=fake_openai,  # type: ignore[arg-type]
    )

    result = await client.generate_structured(
        system_prompt="Verify",
        user_prompt="Check claim",
        response_model=EvidenceVerdict,
        use_strong_model=True,
    )

    assert result.verdict == Verdict.SUPPORTED
    assert attempted_models.count("gemini-2.5-pro") == 4
    assert attempted_models.count("gemini-2.5-flash") == 4
    assert attempted_models[-1] == "gemini-flash-latest"


@pytest.mark.asyncio
async def test_verifier_isolates_transient_claim_failure() -> None:
    """A 503/timeout on one claim must return UNVERIFIABLE (confidence=0.0) without crashing."""
    from app.domain.schemas import ExtractedClaim, TextSpan
    from app.tracing.tracer import ClaimTrace, TraceHop

    class _AlwaysFailingLLM(LLMClient):
        async def generate_structured(self, *args: Any, **kwargs: Any):
            raise RuntimeError("Error code: 503 - Service Unavailable")

    root_paper = PaperMetadata(paper_id="W_ROOT", title="Root Paper", year=2025)
    claim = ExtractedClaim(
        claim_id="claim_fail",
        text="Test claim experiencing transient 503.",
        claim_type=ClaimType.OWN_FINDING,
        source_span=TextSpan(quote="Test claim quote.", section="Results"),
    )
    hop = TraceHop(
        hop=0,
        paper=root_paper,
        status=NodeStatus.RESOLVED,
        source_role=SourceRole.PRIMARY_EMPIRICAL,
        passage_text="Internal results passage.",
        passage_section="Results",
    )
    trace = ClaimTrace(claim_id="claim_fail", hops=[hop], primary_hop=hop)

    verifier = EvidenceVerifier(client=_AlwaysFailingLLM(api_key="test-key"))
    verdict = await verifier.verify(claim=claim, root_paper=root_paper, trace=trace)

    assert verdict.verdict == Verdict.UNVERIFIABLE
    assert verdict.confidence == 0.0
    assert any("503" in w for w in verdict.warnings)


def test_citation_candidate_validation_blocks_future_and_offtopic_papers() -> None:
    """Reject 2025 candidates cited by a 2014 paper and cross-discipline false hits."""
    from app.ingestion.pdf_parser import ParsedReference
    from app.tracing.tracer import validate_citation_candidate

    ref = ParsedReference(
        label="(Hinton et al., 2012)",
        raw_text="Hinton, G. E., Srivastava, N. (2012). Improving neural networks by preventing co-adaptation of feature detectors.",
        title_guess="Improving neural networks by preventing co-adaptation of feature detectors",
    )

    future_paper = PaperMetadata(
        paper_id="W_FUTURE",
        title="Improving neural networks with modern dropout in 2025",
        authors=["G. Hinton"],
        year=2025,
    )
    ok_future, _ = validate_citation_candidate(
        future_paper,
        citing_year=2014,
        label="(Hinton et al., 2012)",
        ref=ref,
        claim_text="Dropout prevents co-adaptation of feature detectors in neural networks.",
    )
    assert ok_future is False

    geology_paper = PaperMetadata(
        paper_id="W_GEO",
        title="Stratigraphic Sediments and Jurassic Basin Formation in Northern Europe",
        authors=["M. Hinton"],
        year=2012,
        abstract="We analyze limestone cores and paleoclimate stratigraphy.",
    )
    ok_geo, _ = validate_citation_candidate(
        geology_paper,
        citing_year=2014,
        label="(Hinton et al., 2012)",
        ref=ref,
        claim_text="Dropout prevents co-adaptation of feature detectors in neural networks.",
    )
    assert ok_geo is False

    real_hinton = PaperMetadata(
        paper_id="W_REAL_HINTON",
        title="Improving neural networks by preventing co-adaptation of feature detectors",
        authors=["Geoffrey E. Hinton", "Nitish Srivastava"],
        year=2012,
        abstract="Dropout randomly omits feature detectors on each training case.",
    )
    ok_real, _ = validate_citation_candidate(
        real_hinton,
        citing_year=2014,
        label="(Hinton et al., 2012)",
        ref=ref,
        claim_text="Dropout prevents co-adaptation of feature detectors in neural networks.",
    )
    assert ok_real is True


def test_own_finding_internal_retrieval_picks_diverse_results_passages(tmp_path: Path) -> None:
    """Each OWN_FINDING retrieves its specific Results/Experiments passages instead of Background."""
    from app.domain.schemas import ExtractedClaim, QuantitativeMetrics, TextSpan
    from app.tracing.passage_locator import PassageLocator

    pdf = _create_pdf(
        tmp_path / "goodfellow_like.pdf",
        [
            "Generative Adversarial Nets",
            "Abstract",
            "We propose a new framework for estimating generative models via an adversarial process.",
            "1. Background",
            "Deep generative models have had less impact due to difficulty of approximating intractable probabilistic computations.",
            "5. Experiments",
            "We trained adversarial nets on MNIST achieving a Parzen window log-likelihood estimate of 225 +/- 2.",
            "The generator net used a mixture of rectifier linear activations and sigmoid activations, while the discriminator net used maxout activations with dropout.",
            "For TFD evaluation, Gaussian Parzen window fitting with RBF kernels yielded log-likelihood 2057 +/- 26.",
        ],
    )
    doc = PDFParser().parse(pdf)
    locator = PassageLocator()

    claim_mnist = ExtractedClaim(
        claim_id="c_mnist",
        text="Adversarial nets achieved a Parzen window log-likelihood of 225 on MNIST.",
        claim_type=ClaimType.OWN_FINDING,
        source_span=TextSpan(quote="We propose a new framework for estimating generative models.", section="Abstract"),
        metrics=QuantitativeMetrics(population_or_dataset="MNIST", effect_size="225 +/- 2"),
    )
    claim_dropout = ExtractedClaim(
        claim_id="c_dropout",
        text="The discriminator used maxout activations combined with dropout regularization.",
        claim_type=ClaimType.OWN_FINDING,
        source_span=TextSpan(quote="We propose a new framework for estimating generative models.", section="Abstract"),
    )

    ev_mnist = locator.locate_internal_evidence(doc, claim_mnist, top_k=3)
    ev_dropout = locator.locate_internal_evidence(doc, claim_dropout, top_k=3)

    assert ev_mnist is not None and "MNIST" in ev_mnist.candidates[0] and "225" in ev_mnist.candidates[0]
    assert ev_dropout is not None and "maxout" in ev_dropout.candidates[0] and "dropout" in ev_dropout.candidates[0]
    assert ev_mnist.candidates[0] != ev_dropout.candidates[0]
    assert ev_mnist.section == "Results"


@pytest.mark.asyncio
async def test_cited_claim_never_self_verifies_on_hop_zero() -> None:
    """A CITED_CLAIM with no external hop resolved must be UNVERIFIABLE, never SUPPORTED."""
    from app.domain.schemas import ExtractedClaim, TextSpan
    from app.tracing.tracer import ClaimTrace, TraceHop

    root_paper = PaperMetadata(paper_id="W_ROOT", title="Goodfellow et al.", year=2014)
    claim = ExtractedClaim(
        claim_id="c_cited_unresolved",
        text="Prior work by Bengio et al. (2013) introduced generative stochastic networks.",
        claim_type=ClaimType.CITED_CLAIM,
        source_span=TextSpan(quote="Bengio et al. (2013) proposed GSNs.", section="Background"),
        cited_ref_labels=["(Bengio et al., 2013)"],
    )
    hop0 = TraceHop(
        hop=0,
        paper=root_paper,
        status=NodeStatus.RESOLVED,
        source_role=SourceRole.PRIMARY_EMPIRICAL,
        passage_text="Bengio et al. (2013) proposed GSNs.",
        passage_section="Background",
    )
    trace = ClaimTrace(claim_id="c_cited_unresolved", hops=[hop0], primary_hop=hop0)

    verifier = EvidenceVerifier(client=_FakeLLMClient())
    verdict = await verifier.verify(claim=claim, root_paper=root_paper, trace=trace)

    assert verdict.verdict == Verdict.UNVERIFIABLE
    assert "No external source resolved to verify this citation" in verdict.warnings


def test_narrative_citation_recovery_and_pdf_year_cap(tmp_path: Path) -> None:
    """Recover `Author (Year)` from year-only or empty labels and cap inferred PDF year to current year."""
    from datetime import datetime

    from app.domain.schemas import ExtractedClaim, TextSpan
    from app.ingestion.pdf_parser import ParsedReference, infer_document_year
    from app.tracing.tracer import _match_reference, _recover_citation_labels

    claim_en = ExtractedClaim(
        claim_id="c_szegedy",
        text="Adversarial examples transfer across neural architectures.",
        claim_type=ClaimType.CITED_CLAIM,
        source_span=TextSpan(
            quote="As demonstrated by Szegedy et al. (2014b), small perturbations fool deep networks.",
            section="Introduction",
        ),
        cited_ref_labels=["(2014b)"],
    )
    recovered_en = _recover_citation_labels(claim_en, claim_en.cited_ref_labels)
    assert recovered_en == ["Szegedy et al. (2014b)"]

    claim_es = ExtractedClaim(
        claim_id="c_mucino",
        text="La adherencia terapéutica aumentó con seguimiento telemático.",
        claim_type=ClaimType.CITED_CLAIM,
        source_span=TextSpan(
            quote="Según Muciño y cols. (2020), el seguimiento telemático mejora la adherencia.",
            section="Introducción",
        ),
        cited_ref_labels=[],
    )
    recovered_es = _recover_citation_labels(claim_es, claim_es.cited_ref_labels)
    assert recovered_es == ["Muciño y cols. (2020)"]

    refs = [
        ParsedReference(
            label="[1]",
            raw_text="Szegedy, C., Zaremba, W. (2014). Intriguing properties of neural networks.",
            title_guess="Intriguing properties of neural networks",
        ),
        ParsedReference(
            label="[2]",
            raw_text="Mucino, R. et al. (2020). Seguimiento telematico y adherencia terapeutica.",
            title_guess="Seguimiento telematico y adherencia terapeutica",
        ),
    ]
    assert _match_reference(recovered_en[0], refs) == refs[0]
    assert _match_reference(recovered_es[0], refs) == refs[1]

    future_year = datetime.now().year + 2
    pdf = _create_pdf(
        tmp_path / "year_cap.pdf",
        [
            "Clinical Study With Future Grant Deadline",
            f"Published 2024. Grant cycle runs through {future_year}.",
            "Abstract",
            "Sample clinical text.",
        ],
    )
    doc = PDFParser().parse(pdf)
    inferred = infer_document_year(doc)
    assert inferred == 2024
    assert inferred <= datetime.now().year


def test_cross_lingual_spanish_claim_citing_english_supply_chain_paper() -> None:
    """Spanish claim citing `(Ivanov & Dolgui, 2021)` accepts English supply-chain paper while blocking future years."""
    from app.ingestion.pdf_parser import ParsedReference
    from app.tracing.tracer import _match_reference, validate_citation_candidate

    spanish_claim = (
        "Los gemelos digitales fortalecen la resiliencia de la cadena de suministro frente a disrupciones "
        "y riesgos operativos en la industria moderna."
    )
    label = "(Ivanov & Dolgui, 2021)"

    english_candidate = PaperMetadata(
        paper_id="W_IVANOV_2021",
        title="A digital supply chain twin for managing the disruption risks and resilience in the era of Industry 4.0",
        authors=["Dmitry Ivanov", "Alexandre Dolgui"],
        year=2021,
        doi="10.1080/09537287.2020.1768450",
        abstract="We conceptualize a digital twin for supply chain disruption risk management and resilience.",
    )

    bib_refs = [
        ParsedReference(
            label="Ivanov, 2021",
            raw_text=(
                "Ivanov, D., & Dolgui, A. (2021). A digital supply chain twin for managing the disruption "
                "risks and resilience in the era of Industry 4.0. Production Planning & Control."
            ),
            title_guess="A digital supply chain twin for managing the disruption risks and resilience in the era of Industry 4.0",
        )
    ]
    matched_ref = _match_reference(label, bib_refs)
    assert matched_ref == bib_refs[0]

    ok_with_bib, reason_bib = validate_citation_candidate(
        english_candidate,
        citing_year=2024,
        label=label,
        ref=matched_ref,
        claim_text=spanish_claim,
    )
    assert ok_with_bib is True, f"Expected acceptance with English bib title, got: {reason_bib}"

    ok_no_bib, reason_no_bib = validate_citation_candidate(
        english_candidate,
        citing_year=2024,
        label=label,
        ref=None,
        claim_text=spanish_claim,
        is_top_search_result=True,
    )
    assert ok_no_bib is True, f"Expected cross-lingual co-author+year acceptance, got: {reason_no_bib}"

    wamba_candidate = PaperMetadata(
        paper_id="W_WAMBA_2020",
        title="Performance effects of big data analytics and supply chain ambidexterity",
        authors=["Samuel Fosso Wamba", "Rameshwar Dubey"],
        year=2020,
    )
    ok_wamba, reason_wamba = validate_citation_candidate(
        wamba_candidate,
        citing_year=2024,
        label="(Wamba et al., 2020)",
        ref=None,
        claim_text="La analítica de datos mejora el desempeño organizacional en cadenas de suministro.",
        is_top_search_result=True,
    )
    assert ok_wamba is True, f"Expected Wamba cross-lingual acceptance, got: {reason_wamba}"

    future_ivanov = english_candidate.model_copy(update={"year": 2026})
    ok_future, _ = validate_citation_candidate(
        future_ivanov,
        citing_year=2022,
        label=label,
        ref=None,
        claim_text=spanish_claim,
        is_top_search_result=True,
    )
    assert ok_future is False


def test_spanish_reference_headings_and_grouped_numeric_citations(tmp_path: Path) -> None:
    """Recognize Spanish bibliography headings, `1.`/`1)`/`[1]` formats, and grouped `[3, 4]` citations."""
    from app.ingestion.pdf_parser import _detect_section_heading
    from app.tracing.tracer import _expand_citation_labels, _match_reference

    for heading in (
        "Referencias",
        "7. Referencias bibliográficas",
        "Bibliografía",
        "Literatura citada",
        "Fuentes",
    ):
        assert _detect_section_heading(heading) == "References", f"Failed heading: {heading}"

    pdf_paren = _create_pdf(
        tmp_path / "spanish_paren_refs.pdf",
        [
            " Estudio sobre Logística Hospitalaria",
            "Resumen",
            "Se analizan modelos de inventario hospitalario.",
            "Introducción",
            "Diversos estudios previos demuestran mejoras con trazabilidad digital [3, 4].",
            "Referencias bibliográficas",
            "1) Tang, O. & Musa, S. N. (2011). Identifying risk issues and research advancements in supply chain risk management.",
            "2) Ivanov, D. (2020). Predicting the impacts of epidemic outbreaks on global supply chains.",
            "3) Álvarez, M. & Gómez, L. (2021). Optimización de inventarios clínicos mediante sensores IoT.",
            "4) de la Torre, R. et al. (2022). Resiliencia operativa en redes de distribución sanitaria.",
        ],
    )
    doc = PDFParser().parse(pdf_paren)
    assert len(doc.references) == 4

    expanded = _expand_citation_labels(["[3, 4]"])
    assert expanded == ["[3]", "[4]"]
    assert _expand_citation_labels(["[1-3]"]) == ["[1]", "[2]", "[3]"]

    ref_3 = _match_reference(expanded[0], doc.references)
    ref_4 = _match_reference(expanded[1], doc.references)
    assert ref_3 is not None and "Álvarez" in ref_3.raw_text
    assert ref_4 is not None and "de la Torre" in ref_4.raw_text


@pytest.mark.asyncio
async def test_multi_hop_verifier_preserves_hop1_support_over_tangential_hop2_abstract() -> None:
    """Verifier sends all resolved external hops and never overwrites Hop 1 support with a tangential Hop 2 abstract."""
    from app.domain.schemas import ExtractedClaim, TextSpan
    from app.tracing.tracer import ClaimTrace, TraceHop

    captured_prompts: list[tuple[str, str]] = []

    class _InspectingLLM(LLMClient):
        async def generate_structured(
            self,
            system_prompt: str,
            user_prompt: str,
            response_model: type[T],
            use_strong_model: bool = False,
            max_retries: int = 2,
        ) -> T:
            captured_prompts.append((system_prompt, user_prompt))
            if response_model is _LLMVerificationOutput:
                return response_model.model_validate(
                    {
                        "verdict": Verdict.SUPPORTED.value,
                        "confidence": 0.93,
                        "summary": "Hop 1 directly confirms the 88.4 F1 score; Hop 2 (BERT) is only a tangential backbone reference.",
                        "methodology_strength": "Empirical benchmark (Full PDF, Hop 1)",
                        "source_quote": "Our domain model achieved 88.4 F1 on the clinical NER test split.",
                        "warnings": [],
                    }
                )
            return response_model.model_validate(
                {
                    "drift_severity": DriftSeverity.NONE.value,
                    "drift_timeline": [],
                }
            )

    root_paper = PaperMetadata(paper_id="W_ROOT", title="Clinical NLP Survey", year=2025)
    hop1_paper = PaperMetadata(paper_id="W_HOP1", title="Clinical NER Benchmark Study", year=2022)
    hop2_bert = PaperMetadata(
        paper_id="W_BERT",
        title="BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding",
        year=2019,
    )

    hop1 = TraceHop(
        hop=1,
        paper=hop1_paper,
        status=NodeStatus.RESOLVED,
        source_role=SourceRole.BRIDGE_CITATION,
        passage_text="Our domain model achieved 88.4 F1 on the clinical NER test split using BERT-base.",
        passage_section="Results",
        from_abstract_only=False,
        citation_label="[5]",
    )
    hop2 = TraceHop(
        hop=2,
        paper=hop2_bert,
        status=NodeStatus.RESOLVED,
        source_role=SourceRole.PRIMARY_EMPIRICAL,
        passage_text="We introduce a new language representation model called BERT.",
        passage_section="Abstract",
        from_abstract_only=True,
        citation_label="[12]",
    )

    trace = ClaimTrace(claim_id="c_ner", hops=[hop1, hop2], primary_hop=hop2)
    claim = ExtractedClaim(
        claim_id="c_ner",
        text="El modelo alcanzó 88.4 F1 en reconocimiento de entidades clínicas [5].",
        claim_type=ClaimType.CITED_CLAIM,
        source_span=TextSpan(quote="Alcanzó 88.4 F1 en NER clínico [5].", section="Introduction"),
        cited_ref_labels=["[5]"],
    )

    llm = _InspectingLLM(api_key="test-key")
    verifier = EvidenceVerifier(client=llm, analyzer=DriftAnalyzer(client=llm))
    verdict = await verifier.verify(claim=claim, root_paper=root_paper, trace=trace)

    assert verdict.verdict == Verdict.SUPPORTED
    assert verdict.primary_paper_id == "W_HOP1"
    assert "88.4 F1" in (verdict.source_quote or "")

    sys_prompt, usr_prompt = captured_prompts[0]
    assert "never mark `MISATTRIBUTED` merely because another tangential" in sys_prompt
    assert "Hop 1" in usr_prompt and "Clinical NER Benchmark Study" in usr_prompt
    assert "Hop 2" in usr_prompt and "BERT: Pre-training" in usr_prompt


def test_anti_homonym_filter_rejects_disjoint_domain_covid_for_oncology_claim() -> None:
    """Author+year search without DOI must reject off-topic homonyms (e.g. COVID-19 for a cancer claim)."""
    from app.tracing.tracer import validate_citation_candidate

    oncology_claim = (
        "La inmunoterapia dirigida reduce el crecimiento tumoral en pacientes con cáncer de mama triple negativo."
    )
    covid_homonym = PaperMetadata(
        paper_id="W_COVID_WANG_2020",
        title="Clinical Characteristics of 138 Hospitalized Patients With 2019 Novel Coronavirus-Infected Pneumonia in Wuhan",
        authors=["Dawei Wang", "Bo Hu"],
        year=2020,
        abstract="We describe clinical features of SARS-CoV-2 and COVID-19 pneumonia patients in Wuhan.",
    )
    ok_covid, _reason_covid = validate_citation_candidate(
        covid_homonym,
        citing_year=2024,
        label="(Wang et al., 2020)",
        ref=None,
        claim_text=oncology_claim,
        is_top_search_result=True,
    )
    assert ok_covid is False

    oncology_match = PaperMetadata(
        paper_id="W_ONCO_WANG_2020",
        title="Targeted immunotherapy reduces tumor progression in triple-negative breast cancer",
        authors=["Dawei Wang", "Lin Zhang"],
        year=2020,
        abstract="Checkpoint immunotherapy inhibited solid tumor growth in breast cancer cohorts.",
    )
    ok_onco, reason_onco = validate_citation_candidate(
        oncology_match,
        citing_year=2024,
        label="(Wang et al., 2020)",
        ref=None,
        claim_text=oncology_claim,
        is_top_search_result=True,
    )
    assert ok_onco is True, f"Expected valid oncology match, got: {reason_onco}"


@pytest.mark.asyncio
async def test_own_finding_drift_timeline_has_only_hop_zero() -> None:
    """OWN_FINDING must produce only Hop 0 (never a synthetic Hop 1 pointing to the same paper)."""
    from app.domain.schemas import ExtractedClaim, TextSpan
    from app.tracing.tracer import ClaimTrace, TraceHop

    root_paper = PaperMetadata(paper_id="W_ROOT_OWN", title="Internal Clinical Trial Study", year=2025)
    claim = ExtractedClaim(
        claim_id="c_own_1",
        text="Our intervention reduced hospital readmissions by 22% (N=310, p=0.004).",
        claim_type=ClaimType.OWN_FINDING,
        source_span=TextSpan(
            quote="Our intervention reduced hospital readmissions by 22% (N=310, p=0.004).",
            section="Abstract",
        ),
    )
    hop0 = TraceHop(
        hop=0,
        paper=root_paper,
        status=NodeStatus.RESOLVED,
        source_role=SourceRole.PRIMARY_EMPIRICAL,
        passage_text="Table 2 shows a 22% reduction in 30-day readmissions across N=310 patients (p=0.004).",
        passage_section="Results",
    )
    trace = ClaimTrace(claim_id="c_own_1", hops=[hop0], primary_hop=hop0)

    analyzer = DriftAnalyzer(client=_FakeLLMClient())
    severity, timeline = await analyzer.analyze(claim=claim, root_paper=root_paper, trace=trace)

    assert severity == DriftSeverity.NONE
    assert len(timeline) == 1
    assert timeline[0].hop == 0
    assert timeline[0].paper_id == root_paper.paper_id
    assert "internal evidence from the audited study" in timeline[0].distortion_note.lower()


@pytest.mark.asyncio
async def test_unlock_paywall_claim_with_manual_pdf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Human-in-the-loop PDF upload unlocks a PAYWALL_BLOCKED claim and updates SQLite + graph."""
    from app.domain.schemas import (
        EvidenceVerdict,
        ExtractedClaim,
        GraphEdge,
        GraphNode,
        GraphPosition,
        TextSpan,
        TraceGraph,
    )
    from app.routes import reviews as reviews_route_module

    test_db = Database(db_path=tmp_path / "test_unlock.db")
    await test_db.init_db()
    monkeypatch.setattr(db_module, "db", test_db)

    fake_llm = _FakeLLMClient()
    monkeypatch.setattr(reviews_route_module, "source_classifier", SourceClassifier(client=fake_llm))
    monkeypatch.setattr(
        reviews_route_module,
        "evidence_verifier",
        EvidenceVerifier(client=fake_llm, analyzer=DriftAnalyzer(client=fake_llm)),
    )

    root_paper = PaperMetadata(paper_id="W_ROOT_U", title="Root Review", year=2025)
    claim = ExtractedClaim(
        claim_id="claim_pw",
        text="Our protocol improved memory recall scores by 18% across 240 adult participants.",
        claim_type=ClaimType.CITED_CLAIM,
        source_span=TextSpan(quote="Recall improved by 18% [4].", section="Introduction"),
        cited_ref_labels=["[4]"],
    )
    initial_review = ReviewResult(
        review_id="rev_unlock_01",
        status=ReviewStatus.COMPLETED,
        root_paper=root_paper,
        claims=[claim],
        verdicts=[
            EvidenceVerdict(
                claim_id="claim_pw",
                verdict=Verdict.UNVERIFIABLE,
                confidence=0.35,
                summary="Paywall blocked",
                primary_paper_id="W_LOCKED",
                warnings=["Paywall blocked"],
            )
        ],
        graph=TraceGraph(
            nodes=[
                GraphNode(
                    id="W_ROOT_U",
                    type="paperNode",
                    data={"paper_id": "W_ROOT_U", "title": "Root Review", "hop": 0, "status": NodeStatus.RESOLVED.value, "claim_ids": ["claim_pw"]},
                    position=GraphPosition(x=0, y=0),
                ),
                GraphNode(
                    id="W_LOCKED",
                    type="paperNode",
                    data={"paper_id": "W_LOCKED", "title": "Locked Study", "hop": 1, "status": NodeStatus.PAYWALL_BLOCKED.value, "claim_ids": ["claim_pw"]},
                    position=GraphPosition(x=360, y=0),
                ),
            ],
            edges=[
                GraphEdge(
                    id="W_ROOT_U__W_LOCKED__claim_pw",
                    source="W_ROOT_U",
                    target="W_LOCKED",
                    label="[4] PAYWALL",
                    animated=True,
                    data={"claim_id": "claim_pw", "citation_label": "[4]", "relation": "paywall_blocked"},
                )
            ],
        ),
        overall_fidelity_score=50.0,
    )
    await test_db.save_review_result(initial_review)

    class _SupportedVerifier(EvidenceVerifier):
        async def verify(self, *, claim, root_paper, trace):
            return EvidenceVerdict(
                claim_id=claim.claim_id,
                verdict=Verdict.SUPPORTED,
                confidence=0.95,
                drift_severity=DriftSeverity.NONE,
                summary="Manual PDF confirmed the 18% recall improvement.",
                methodology_strength="Randomized Trial (Full PDF)",
                source_quote=trace.primary_hop.passage_text[:120] if trace.primary_hop else None,
                primary_paper_id=trace.primary_hop.paper.paper_id if trace.primary_hop else None,
                drift_timeline=[],
                warnings=list(trace.warnings),
            )

    monkeypatch.setattr(reviews_route_module, "evidence_verifier", _SupportedVerifier(client=fake_llm))

    manual_pdf = _create_pdf(
        tmp_path / "unlocked_source.pdf",
        [
            "Locked Study Full Text",
            "Results",
            "Across 240 adult participants, our protocol improved memory recall scores by 18% (p=0.003).",
        ],
    )

    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/reviews/rev_unlock_01/claims/claim_pw/unlock-pdf",
            files={"file": ("unlocked_source.pdf", manual_pdf.read_bytes(), "application/pdf")},
            data={"paper_id": "W_LOCKED"},
        )
        assert resp.status_code == 200
        updated = ReviewResult.model_validate(resp.json())
        assert updated.verdicts[0].verdict == Verdict.SUPPORTED
        assert updated.overall_fidelity_score == 100.0
        locked_node = next(n for n in updated.graph.nodes if n.id == "W_LOCKED")
        assert locked_node.data["status"] == NodeStatus.RESOLVED.value
        assert updated.graph.edges[0].data["relation"] == "supports"


@pytest.mark.asyncio
async def test_delete_review_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """DELETE /api/reviews/{review_id} removes the review from SQLite and returns 404 when missing."""
    import httpx
    from httpx import ASGITransport

    from app.main import app
    from app.storage import database as db_module

    test_db = Database(db_path=tmp_path / "delete_test.db")
    await test_db.init_db()
    monkeypatch.setattr(db_module, "db", test_db)

    await test_db.create_review("rev_to_delete", title="Temporary Audit", status=ReviewStatus.COMPLETED)

    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp_ok = await client.delete("/api/reviews/rev_to_delete")
        assert resp_ok.status_code == 200
        assert resp_ok.json() == {"deleted": True, "review_id": "rev_to_delete"}

        resp_get = await client.get("/api/reviews/rev_to_delete")
        assert resp_get.status_code == 404

        resp_missing = await client.delete("/api/reviews/rev_to_delete")
        assert resp_missing.status_code == 404


