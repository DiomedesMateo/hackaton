"""Domain enumerations for claim verdicts, provenance tracing, and drift analysis."""

from __future__ import annotations

from enum import Enum


class Verdict(str, Enum):
    """Honest verification taxonomy for scientific claims against original evidence."""

    SUPPORTED = "SUPPORTED"
    OVERGENERALIZED = "OVERGENERALIZED"
    CONTRADICTED = "CONTRADICTED"
    MISATTRIBUTED = "MISATTRIBUTED"
    UNVERIFIABLE = "UNVERIFIABLE"
    RETRACTED = "RETRACTED"


class ClaimType(str, Enum):
    """Role of an extracted claim within the audited article."""

    OWN_FINDING = "OWN_FINDING"
    CITED_CLAIM = "CITED_CLAIM"
    METHODOLOGY_CONTEXT = "METHODOLOGY_CONTEXT"


class SourceRole(str, Enum):
    """Evidentiary nature of a paper within a citation chain."""

    PRIMARY_EMPIRICAL = "PRIMARY_EMPIRICAL"
    SECONDARY_REVIEW = "SECONDARY_REVIEW"
    BRIDGE_CITATION = "BRIDGE_CITATION"
    PREPRINT = "PREPRINT"
    UNKNOWN = "UNKNOWN"


class NodeStatus(str, Enum):
    """Resolution outcome for a node in the provenance graph."""

    RESOLVED = "RESOLVED"
    PAYWALL_BLOCKED = "PAYWALL_BLOCKED"
    CIRCULAR_CITATION = "CIRCULAR_CITATION"
    MAX_DEPTH_REACHED = "MAX_DEPTH_REACHED"
    NOT_FOUND = "NOT_FOUND"
    RETRACTED = "RETRACTED"


class ReviewStatus(str, Enum):
    """Lifecycle stages of a scientific review pipeline."""

    PENDING = "PENDING"
    PARSING = "PARSING"
    EXTRACTING = "EXTRACTING"
    TRACING = "TRACING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class DriftSeverity(str, Enum):
    """Magnitude of semantic distortion across citation hops."""

    NONE = "NONE"
    MINOR_EXAGGERATION = "MINOR_EXAGGERATION"
    MAJOR_DISTORTION = "MAJOR_DISTORTION"
    REVERSAL = "REVERSAL"


class RubricVerdict(str, Enum):
    """Standardized 3-class peer-review rubric verdict for dossier evidence checks."""

    VERIFIED = "Verified"
    CONTRADICTED = "Contradicted"
    CANNOT_BE_ASSESSED = "Cannot be assessed"

    SUPPORTED = "Verified"
    PARTIALLY_SUPPORTED = "Contradicted"
    NOT_SUPPORTED = "Contradicted"


class RecommendationDecision(str, Enum):
    """Editorial peer-review recommendation."""

    ACCEPT = "Accept"
    MINOR_REVISION = "Minor revision"
    MAJOR_REVISION = "Major revision"
    REJECT = "Reject"


class ConfidenceLevel(str, Enum):
    """Qualitative confidence tier accompanying the editorial recommendation."""

    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"
