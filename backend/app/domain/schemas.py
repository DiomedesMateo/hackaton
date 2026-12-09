"""Pydantic v2 domain contracts and custom exceptions for SciTrace."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from app.domain.enums import (
    ClaimType,
    ConfidenceLevel,
    DriftSeverity,
    RecommendationDecision,
    ReviewStatus,
    RubricVerdict,
    SourceRole,
    Verdict,
)


class SciTraceError(Exception):
    """Base domain error for SciTrace."""

    def __init__(self, message: str, *, details: Optional[dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class PaywallBlockedError(SciTraceError):
    """Raised when a cited paper cannot be accessed due to a paywall or missing OA PDF."""

    def __init__(
        self,
        message: str = "El artículo citado está protegido por paywall o no tiene PDF open-access.",
        *,
        paper_id: Optional[str] = None,
        doi: Optional[str] = None,
        url: Optional[str] = None,
    ) -> None:
        super().__init__(
            message,
            details={"paper_id": paper_id, "doi": doi, "url": url},
        )
        self.paper_id = paper_id
        self.doi = doi
        self.url = url


class CircularCitationError(SciTraceError):
    """Raised when a citation chain loops back to a previously visited paper."""

    def __init__(
        self,
        message: str = "Se detectó una cita circular en la cadena de trazabilidad.",
        *,
        paper_id: Optional[str] = None,
        cycle_path: Optional[list[str]] = None,
    ) -> None:
        super().__init__(
            message,
            details={"paper_id": paper_id, "cycle_path": cycle_path or []},
        )
        self.paper_id = paper_id
        self.cycle_path = cycle_path or []


class MaxDepthReachedError(SciTraceError):
    """Raised when recursive citation tracing reaches the configured hop limit."""

    def __init__(
        self,
        message: str = "Se alcanzó la profundidad máxima configurada para el rastreo de citas.",
        *,
        depth: Optional[int] = None,
        max_hops: Optional[int] = None,
    ) -> None:
        super().__init__(
            message,
            details={"depth": depth, "max_hops": max_hops},
        )
        self.depth = depth
        self.max_hops = max_hops


class BoundingBox(BaseModel):
    """Exact PDF coordinates (1-indexed page) compatible with pdfjs-dist overlay rendering."""

    page: int = Field(..., ge=1, description="1-indexed page number in the PDF")
    x0: float
    y0: float
    x1: float
    y1: float
    page_width: float = Field(..., gt=0)
    page_height: float = Field(..., gt=0)


class TextSpan(BaseModel):
    """Quoted passage with optional section label and PDF bounding box."""

    quote: str
    section: Optional[str] = None
    bbox: Optional[BoundingBox] = None


class QuantitativeMetrics(BaseModel):
    """Structured empirical numbers attached to a scientific claim."""

    sample_size: Optional[str] = None
    p_value: Optional[str] = None
    effect_size: Optional[str] = None
    confidence_interval: Optional[str] = None
    population_or_dataset: Optional[str] = None


class PaperMetadata(BaseModel):
    """Canonical bibliographic metadata for a root or cited paper."""

    paper_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    year: Optional[int] = None
    doi: Optional[str] = None
    arxiv_id: Optional[str] = None
    openalex_id: Optional[str] = None
    venue: Optional[str] = None
    pdf_url: Optional[str] = None
    abstract: Optional[str] = None
    is_retracted: bool = False
    source_role: SourceRole = SourceRole.UNKNOWN


class ExtractedClaim(BaseModel):
    """Atomic scientific claim extracted from the audited article."""

    claim_id: str
    text: str
    claim_type: ClaimType
    source_span: TextSpan
    cited_ref_labels: list[str] = Field(
        default_factory=list,
        description='Inline citation markers such as ["[12]"] or ["Smith et al., 2020"]',
    )
    metrics: Optional[QuantitativeMetrics] = None


class DriftStep(BaseModel):
    """Snapshot of how a claim is phrased at a specific hop in the citation chain."""

    hop: int = Field(..., ge=0)
    paper_id: str
    paper_title: str
    year: Optional[int] = None
    statement_in_paper: str
    hedge_level: str = Field(
        default="moderate",
        description='Epistemic hedging level, e.g. "cautious", "moderate", or "absolute"',
    )
    distortion_note: str = ""


class EvidenceVerdict(BaseModel):
    """Final verification audit for a single claim against its traced evidence."""

    claim_id: str
    reasoning_steps: list[str] = Field(default_factory=list)
    verdict: Verdict
    confidence: float = Field(..., ge=0.0, le=1.0)
    drift_severity: DriftSeverity = DriftSeverity.NONE
    summary: str
    methodology_strength: str = "unknown"
    source_quote: Optional[str] = None
    primary_paper_id: Optional[str] = None
    primary_section: Optional[str] = None
    primary_page: Optional[int] = None
    drift_timeline: list[DriftStep] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class GraphPosition(BaseModel):
    """2D canvas coordinates for React Flow nodes."""

    x: float = 0.0
    y: float = 0.0


class GraphNode(BaseModel):
    """Node contract directly consumable by @xyflow/react."""

    id: str
    type: str = "paperNode"
    data: dict[str, Any] = Field(default_factory=dict)
    position: Optional[GraphPosition] = None


class GraphEdge(BaseModel):
    """Edge contract directly consumable by @xyflow/react."""

    id: str
    source: str
    target: str
    label: Optional[str] = None
    animated: bool = False
    data: dict[str, Any] = Field(default_factory=dict)


class TraceGraph(BaseModel):
    """Complete provenance DAG linking claims to intermediate and primary sources."""

    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)


class TraceEvent(BaseModel):
    """Real-time progress event streamed via Server-Sent Events (SSE)."""

    review_id: str
    stage: ReviewStatus
    message: str
    progress: int = Field(..., ge=0, le=100)
    payload: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class SupplementArtifact(BaseModel):
    """Metadata and line-indexed summary for an uploaded data/code/supplement file."""

    filename: str
    file_type: str
    line_count: int = 0
    summary: str = ""
    preview_lines: list[str] = Field(default_factory=list)


class EvidenceLocationCitation(BaseModel):
    """Strict traceable citation pointing to a paper ID and exact location."""

    paper_id: str
    section: Optional[str] = None
    page: Optional[int] = None
    figure: Optional[str] = None
    table: Optional[str] = None
    file_line: Optional[str] = None
    quote: Optional[str] = None


def _normalize_rubric_verdict(value: Any) -> Any:
    """Normalize legacy or variant verdict strings into the canonical 3-way rubric labels."""
    if isinstance(value, RubricVerdict):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"verified", "supported"}:
            return RubricVerdict.VERIFIED
        if low in {"contradicted", "not supported", "partially supported", "overgeneralized", "misattributed", "retracted"}:
            return RubricVerdict.CONTRADICTED
        if low in {"cannot be assessed", "unverifiable"}:
            return RubricVerdict.CANNOT_BE_ASSESSED
    return value


class DossierEvidenceCheck(BaseModel):
    """Per-claim rubric verdict with traceable citations."""

    claim_number: int = Field(..., ge=1)
    claim_id: str
    claim_text: str
    verdict: RubricVerdict
    audit_verdict: Optional[Verdict] = None
    rationale: str
    citations: list[EvidenceLocationCitation] = Field(default_factory=list)

    @field_validator("verdict", mode="before")
    @classmethod
    def _coerce_verdict(cls, v: Any) -> Any:
        return _normalize_rubric_verdict(v)


class DataCodeCheckItem(BaseModel):
    """Single item verified, failed, or not runnable in data/code inspection."""

    item: str
    location: Optional[str] = None
    details: str


class DataAndCodeCheck(BaseModel):
    """Structured audit of supplied data tables and code artifacts."""

    verified: list[DataCodeCheckItem] = Field(default_factory=list)
    failed: list[DataCodeCheckItem] = Field(default_factory=list)
    could_not_be_run: list[DataCodeCheckItem] = Field(default_factory=list)
    summary: str = ""


class ReportingGaps(BaseModel):
    """Documented methodological/citation problems kept strictly separate from missing info."""

    documented_problems: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)


class EditorialRecommendation(BaseModel):
    """Editorial decision with qualitative + numeric confidence."""

    decision: RecommendationDecision
    confidence_level: ConfidenceLevel
    confidence_percent: int = Field(..., ge=0, le=100)
    justification: str


class ReviewDossier(BaseModel):
    """Complete 7-section peer-review dossier per paper."""

    summary: str
    main_claims: list[str] = Field(default_factory=list)
    evidence_check: list[DossierEvidenceCheck] = Field(default_factory=list)
    data_and_code_check: DataAndCodeCheck = Field(default_factory=DataAndCodeCheck)
    reporting_gaps: ReportingGaps = Field(default_factory=ReportingGaps)
    questions_for_authors: list[str] = Field(default_factory=list)
    recommendation: EditorialRecommendation
    language: str = "en"


class CollectionCriticalFinding(BaseModel):
    """High-priority finding across a collection of audited papers."""

    paper_id: str
    review_id: str
    paper_title: str
    claim_id: str
    verdict: RubricVerdict
    summary: str
    location: str

    @field_validator("verdict", mode="before")
    @classmethod
    def _coerce_verdict(cls, v: Any) -> Any:
        return _normalize_rubric_verdict(v)


class CollectionSummary(BaseModel):
    """Consolidated summary across all (or selected) audited papers in SQLite."""

    total_papers: int = 0
    review_ids: list[str] = Field(default_factory=list)
    recommendation_distribution: dict[str, int] = Field(default_factory=dict)
    verdict_distribution: dict[str, int] = Field(default_factory=dict)
    recurring_patterns: list[str] = Field(default_factory=list)
    critical_findings: list[CollectionCriticalFinding] = Field(default_factory=list)
    executive_summary: str = ""
    markdown: str = ""
    language: str = "en"
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class GlobalAuditFinding(BaseModel):
    """Strictly grounded manuscript-wide methodological, statistical, factual, or bibliographic flaw."""

    category: Literal[
        "experimental_design",
        "selection_or_confounding_bias",
        "statistical_fallacy",
        "internal_contradiction",
        "scientific_factual_error",
        "bibliographic_anomaly",
        "visual_figure_inconsistency",
    ]
    severity: Literal["medium", "high"]
    page: int = Field(..., ge=1)
    section: str
    verbatim_quote: str = Field(..., min_length=6)
    conflicting_location: Optional[str] = None
    problem: str = Field(..., min_length=12)
    author_question: Optional[str] = None


class TokenUsageSummary(BaseModel):
    """Tracked LLM token consumption, call count, latency, and estimated API cost per paper."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    llm_calls: int = 0
    estimated_cost_usd: Optional[float] = None
    models_used: list[str] = Field(default_factory=list)
    elapsed_seconds: Optional[float] = None


from app.analysis_runner import CodeAuditFinding, ReanalysisAudit, ScriptExecutionResult
from app.data_profiler import ColumnProfile, DatasetProfile
from app.effect_size import EffectSizeAudit, EffectSizeResult
from app.figure_auditor import FigureAudit, FigureFinding
from app.forensics import ForensicAlert, ForensicAudit
from app.grounding import GroundingAudit, GroundingIssue
from app.retraction_check import RetractionAudit, RetractionRecord
from app.stats_check import StatisticalAlert, StatisticalAudit
from app.table_text_check import TableTextAlert, TableTextAudit


class ReviewResult(BaseModel):
    """Complete persisted and API-served output of a scientific paper audit."""

    review_id: str
    status: ReviewStatus = ReviewStatus.PENDING
    root_paper: Optional[PaperMetadata] = None
    claims: list[ExtractedClaim] = Field(default_factory=list)
    verdicts: list[EvidenceVerdict] = Field(default_factory=list)
    graph: TraceGraph = Field(default_factory=TraceGraph)
    overall_fidelity_score: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    dossier: Optional[ReviewDossier] = None
    forensic_audit: Optional[ForensicAudit] = None
    statistical_audit: Optional[StatisticalAudit] = None
    dataset_profiles: list[DatasetProfile] = Field(default_factory=list)
    reanalysis_audit: Optional[ReanalysisAudit] = None
    grounding_audit: Optional[GroundingAudit] = None
    retraction_audit: Optional[RetractionAudit] = None
    table_text_audit: Optional[TableTextAudit] = None
    effect_size_audit: Optional[EffectSizeAudit] = None
    figure_audit: Optional[FigureAudit] = None
    global_audit_findings: list[GlobalAuditFinding] = Field(default_factory=list)
    supplements: list[SupplementArtifact] = Field(default_factory=list)
    usage: Optional[TokenUsageSummary] = None
    language: str = "en"
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    error: Optional[str] = None
