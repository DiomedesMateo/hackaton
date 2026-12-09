"""Forensic scientific claim verifier and overall fidelity score aggregator."""

from __future__ import annotations

import re
from typing import Optional

from pydantic import BaseModel, Field

from app.domain.enums import ClaimType, DriftSeverity, NodeStatus, Verdict
from app.domain.schemas import DriftStep, EvidenceVerdict, ExtractedClaim, PaperMetadata
from app.llm.client import LLMClient, PROMPT_VERIFY_EVIDENCE, llm_client
from app.tracing.tracer import ClaimTrace, TraceHop
from app.verification.drift_analyzer import DriftAnalyzer, drift_analyzer

_VERDICT_BASE_SCORES: dict[Verdict, tuple[float, float]] = {
    Verdict.SUPPORTED: (100.0, 1.0),
    Verdict.OVERGENERALIZED: (50.0, 1.1),
    Verdict.UNVERIFIABLE: (50.0, 0.5),
    Verdict.MISATTRIBUTED: (20.0, 1.2),
    Verdict.CONTRADICTED: (5.0, 1.5),
    Verdict.RETRACTED: (0.0, 1.8),
}

_INTERNAL_NO_DATA_SUPPORTED_WEIGHT = 0.55

_GLOBAL_HIGH_PENALTY = 10.0
_GLOBAL_MEDIUM_PENALTY = 4.0
_GLOBAL_MAX_TOTAL_PENALTY = 55.0

_DRIFT_PENALTY: dict[DriftSeverity, float] = {
    DriftSeverity.NONE: 0.0,
    DriftSeverity.MINOR_EXAGGERATION: 4.0,
    DriftSeverity.MAJOR_DISTORTION: 10.0,
    DriftSeverity.REVERSAL: 15.0,
}

_VERIFIER_SYSTEM_PROMPT = (
    f"{PROMPT_VERIFY_EVIDENCE}\n\n"
    "ADDITIONAL FORENSIC RIGOR RULES (MANDATORY):\n"
    "1. Do NOT mark `CONTRADICTED` when the evidence merely mentions another additional item within the "
    "same dataset, resolution, or study (e.g., \"Also approved...\", \"In addition...\"), unless both "
    "statements are logically mutually exclusive (opposite direction, null effect vs. claimed effect, "
    "impossible arithmetic, or refuted exclusivity claim).\n"
    "2. For `OWN_FINDING`, prioritize contrasting Abstract/Summary claims against Results, Tables, or "
    "Methods sections of the same PDF instead of echoing the exact same Abstract sentence as independent "
    "evidence; if the Abstract contradicts or exaggerates Methods/Results/Tables (e.g., different `n`, "
    "`p > 0.05` sold as effect, missing control group, percentages >100%), downgrade to `OVERGENERALIZED` "
    "or `CONTRADICTED` citing the two colliding locations.\n"
    "3. If at least one primary or bridge source in the chain (Hop 1..N) explicitly confirms the claim's "
    "data and attribution with no checklist failures, emit `SUPPORTED` using that passage as primary "
    "evidence; never mark `MISATTRIBUTED` merely because another tangential or paywalled node in the chain "
    "covers a different aspect.\n"
    "4. When recomputed dataset tests or sandboxed script execution outputs are provided in the forensic "
    "context, treat those empirical computations as authoritative: if they contradict the paper's numbers "
    "or reveal code bugs (e.g. data leakage, wrong p-value, failed execution), emit `CONTRADICTED` citing "
    "the exact file/column/line. If an `OWN_FINDING` depends on unverified missing data ('data not shown') "
    "or unreadable plots with no numeric evidence in text/tables/supplements, emit `UNVERIFIABLE`.\n"
    "5. When external evidence is marked `ABSTRACT ONLY` and the abstract does not explicitly confirm or "
    "contradict the claim's specific quantitative/methodological details, emit `UNVERIFIABLE` instead of guessing."
)


class _LLMVerificationOutput(BaseModel):
    """Reasoning-first structured LLM output for forensic comparison + integrated citation drift."""

    reasoning_steps: list[str] = Field(
        default_factory=list,
        description=(
            "MANDATORY FIRST: step-by-step skeptical checks on (1) arithmetic/N/p-values/recomputed data, "
            "(2) internal contradictions Abstract vs. Methods/Tables/Code, (3) spin/logical leaps, "
            "(4) methodological flaws (control group, leakage, denominators), and (5) exact colliding locations."
        ),
    )
    critical_audit_notes: str = Field(
        default="",
        description="Critical pre-verdict synthesis citing exact visible locations (`[p. N]`, Table, `file:line`) for any collision.",
    )
    verdict: Verdict
    confidence: float = Field(..., ge=0.0, le=1.0)
    summary: str = Field(..., min_length=5)
    methodology_strength: str = Field(
        default="Unknown",
        description='e.g. "RCT / Meta-analysis", "Recomputed from raw data/code", "Internal Table/Result (no raw data)", "Observational"',
    )
    source_quote: Optional[str] = Field(
        default=None,
        description="Brief verbatim quote copied word-for-word from the primary evidence passage (original language; never fabricated)",
    )
    supporting_paper_id: Optional[str] = Field(
        default=None,
        description="Exact paper_id of the hop (Hop 0..N) whose passage decides the verdict",
    )
    drift_severity: DriftSeverity = Field(
        default=DriftSeverity.NONE,
        description="Semantic distortion across citation hops (NONE for OWN_FINDING)",
    )
    drift_timeline: list[DriftStep] = Field(
        default_factory=list,
        description="Optional hop-by-hop citation drift timeline when external hops (Hop 1..N) are present",
    )
    warnings: list[str] = Field(default_factory=list)


def _select_verdict_anchor_hop(
    resolved_hops: list[TraceHop],
    llm_result: _LLMVerificationOutput,
    default_primary_hop: Optional[TraceHop],
) -> TraceHop:
    """Choose the hop whose evidence actually anchors the verdict without overwriting Hop 1 with a tangential abstract."""
    if llm_result.supporting_paper_id:
        target_id = llm_result.supporting_paper_id.strip()
        for hop in resolved_hops:
            if hop.paper.paper_id == target_id:
                return hop

    if llm_result.source_quote and len(llm_result.source_quote.strip()) >= 15:
        norm_quote = " ".join(llm_result.source_quote.lower().split())
        quote_words = {w for w in norm_quote.split() if len(w) >= 4}
        ordered_candidates = sorted(resolved_hops, key=lambda h: (h.from_abstract_only, h.hop))

        for hop in ordered_candidates:
            blob = " ".join(f"{hop.passage_text or ''} {hop.statement_in_paper or ''}".lower().split())
            if norm_quote[:60] in blob:
                return hop

        if quote_words:
            best_hop: Optional[TraceHop] = None
            best_overlap = 0.0
            for hop in ordered_candidates:
                blob_words = {
                    w
                    for w in f"{hop.passage_text or ''} {hop.statement_in_paper or ''}".lower().split()
                    if len(w) >= 4
                }
                ratio = len(quote_words & blob_words) / len(quote_words)
                if ratio > best_overlap:
                    best_overlap = ratio
                    best_hop = hop
            if best_hop is not None and best_overlap >= 0.45:
                return best_hop

    if (
        default_primary_hop is not None
        and default_primary_hop in resolved_hops
        and not (
            llm_result.verdict == Verdict.SUPPORTED
            and default_primary_hop.from_abstract_only
            and any(not h.from_abstract_only for h in resolved_hops)
        )
    ):
        return default_primary_hop

    full_text_hops = [h for h in resolved_hops if not h.from_abstract_only]
    return full_text_hops[0] if full_text_hops else resolved_hops[0]
_INTERNAL_CHUNK_HEADER_RE = re.compile(
    r"^\[([^\]·]+?)(?:\s*·\s*P[aá]g\.\s*(\d+))?\]\s*\n(.*)$",
    re.DOTALL,
)


def _align_internal_passage_location(
    anchor_hop: TraceHop,
    source_quote: Optional[str],
) -> tuple[Optional[str], Optional[int]]:
    """Align primary_section and primary_page when Hop 0 concatenates multiple `[Section · Pág. N]` chunks."""
    default_sec = anchor_hop.passage_section
    default_page = anchor_hop.passage_bbox.page if anchor_hop.passage_bbox else None

    if (
        anchor_hop.hop != 0
        or not source_quote
        or len(source_quote.strip()) < 10
        or not anchor_hop.passage_text
        or "\n\n---\n\n" not in anchor_hop.passage_text
    ):
        return default_sec, default_page

    norm_quote = " ".join(source_quote.lower().split())
    quote_words = {w for w in re.findall(r"[a-z0-9áéíóúñü]+", norm_quote) if len(w) >= 3}

    best_sec: Optional[str] = None
    best_page: Optional[int] = None
    best_score = 0.0

    for raw_chunk in anchor_hop.passage_text.split("\n\n---\n\n"):
        m = _INTERNAL_CHUNK_HEADER_RE.match(raw_chunk.strip())
        if not m:
            continue
        sec = m.group(1).strip() or None
        pg = int(m.group(2)) if m.group(2) else None
        body_norm = " ".join(m.group(3).lower().split())
        if not body_norm:
            continue

        if norm_quote[:80] in body_norm:
            return sec or default_sec, pg if pg is not None else default_page

        if quote_words:
            body_words = {w for w in re.findall(r"[a-z0-9áéíóúñü]+", body_norm) if len(w) >= 3}
            score = len(quote_words & body_words) / len(quote_words)
            if score > best_score:
                best_score = score
                best_sec = sec
                best_page = pg

    if best_score >= 0.50:
        return best_sec or default_sec, best_page if best_page is not None else default_page
    return default_sec, default_page


def _dedupe_warnings(warnings: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in warnings:
        cleaned = item.strip()
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            ordered.append(cleaned)
    return ordered


def _is_internal_unrecomputed_supported(
    item: EvidenceVerdict,
    *,
    root_paper_id: Optional[str],
    has_supplements: bool,
) -> bool:
    """Return True when a SUPPORTED verdict only echoes the audited manuscript with no raw data/code."""
    if item.verdict != Verdict.SUPPORTED:
        return False
    strength = (item.methodology_strength or "").lower()
    if "recomputed" in strength or "sandbox" in strength or has_supplements:
        return False
    if root_paper_id and item.primary_paper_id == root_paper_id:
        return True
    if "internal" in strength and "no raw data" in strength:
        return True
    return False


def compute_overall_fidelity_score(
    verdicts: list[EvidenceVerdict],
    *,
    root_paper_id: Optional[str] = None,
    global_findings: Optional[list[object]] = None,
    figure_findings: Optional[list[object]] = None,
    has_supplements: bool = False,
) -> float:
    """Compute weighted fidelity score (0.0 to 100.0) combining claims + grounded global/visual defects.

    - Externally verified or raw-data-recomputed SUPPORTED claims keep full weight (1.0).
    - Internally self-verified SUPPORTED claims without raw data carry reduced weight (0.55),
      keeping clean real papers at 90-100 while preventing trivial table rows from masking defects.
    - Grounded Red-Team global findings and Vision figure findings apply calibrated deductions
      (-10.0 per high-severity defect, -4.0 per medium-severity defect, capped at -55.0).
    """
    if not verdicts and not global_findings and not figure_findings:
        return 0.0

    weighted_sum = 0.0
    total_weight = 0.0

    for item in verdicts:
        base_score, weight = _VERDICT_BASE_SCORES.get(item.verdict, (50.0, 1.0))
        if _is_internal_unrecomputed_supported(
            item,
            root_paper_id=root_paper_id,
            has_supplements=has_supplements,
        ):
            weight = _INTERNAL_NO_DATA_SUPPORTED_WEIGHT
        penalty = _DRIFT_PENALTY.get(item.drift_severity, 0.0)
        adjusted = max(0.0, base_score - penalty)
        weighted_sum += adjusted * weight
        total_weight += weight

    base_fidelity = (weighted_sum / total_weight) if total_weight > 0.0 else 100.0

    audit_penalty = 0.0
    for finding in list(global_findings or []) + list(figure_findings or []):
        sev = str(getattr(finding, "severity", "medium") or "medium").lower()
        if sev == "high":
            audit_penalty += _GLOBAL_HIGH_PENALTY
        elif sev == "medium":
            audit_penalty += _GLOBAL_MEDIUM_PENALTY
    audit_penalty = min(audit_penalty, _GLOBAL_MAX_TOTAL_PENALTY)

    score = base_fidelity - audit_penalty
    return round(max(0.0, min(100.0, score)), 1)


class EvidenceVerifier:
    """Audits each ExtractedClaim against its ClaimTrace and enriches with drift analysis."""

    def __init__(
        self,
        *,
        client: Optional[LLMClient] = None,
        analyzer: Optional[DriftAnalyzer] = None,
    ) -> None:
        self.client = client or llm_client
        self.analyzer = analyzer or drift_analyzer

    async def verify(
        self,
        *,
        claim: ExtractedClaim,
        root_paper: PaperMetadata,
        trace: ClaimTrace,
        forensic_context: Optional[str] = None,
        language: str = "en",
    ) -> EvidenceVerdict:
        """Emit an honest EvidenceVerdict honoring retractions, paywalls, and semantic drift."""
        warnings = list(trace.warnings)
        primary_hop = trace.primary_hop

        retracted_hops = [
            h for h in trace.hops if h.paper.is_retracted or h.status == NodeStatus.RETRACTED
        ]
        if trace.has_retracted_source or retracted_hops:
            retracted_hop = retracted_hops[0] if retracted_hops else primary_hop
            retracted_title = retracted_hop.paper.title if retracted_hop else "Cited source"
            retracted_id = retracted_hop.paper.paper_id if retracted_hop else None
            warnings.append(
                f"INTEGRITY ALERT: Source '{retracted_title}' is flagged as RETRACTED."
            )

            drift_severity = DriftSeverity.NONE
            drift_timeline = []
            if retracted_hop and retracted_hop.passage_text:
                try:
                    drift_severity, drift_timeline = await self.analyzer.analyze(
                        claim=claim,
                        root_paper=root_paper,
                        trace=trace,
                    )
                except Exception:
                    pass

            return EvidenceVerdict(
                claim_id=claim.claim_id,
                verdict=Verdict.RETRACTED,
                confidence=0.98,
                drift_severity=drift_severity,
                summary=(
                    f"This claim relies on '{retracted_title}', a retracted publication "
                    "according to scientific integrity records."
                ),
                methodology_strength="Retracted publication (invalidated evidence)",
                source_quote=retracted_hop.passage_text[:360] if (retracted_hop and retracted_hop.passage_text) else None,
                primary_paper_id=retracted_id,
                drift_timeline=drift_timeline,
                warnings=_dedupe_warnings(warnings),
            )

        external_hops = [h for h in trace.hops if h.hop >= 1]
        if claim.claim_type == ClaimType.CITED_CLAIM and not external_hops:
            warnings.append("No external source resolved to verify this citation")
            return EvidenceVerdict(
                claim_id=claim.claim_id,
                verdict=Verdict.UNVERIFIABLE,
                confidence=0.25,
                drift_severity=DriftSeverity.NONE,
                summary=(
                    "No external source could be resolved with sufficient certainty to verify "
                    "this cited claim; self-verification against the audited paper was blocked."
                ),
                methodology_strength="Unavailable (no external source resolved)",
                source_quote=None,
                primary_paper_id=None,
                drift_timeline=[],
                warnings=_dedupe_warnings(warnings),
            )

        candidate_hops = (
            [h for h in external_hops if (h.passage_text and h.passage_text.strip()) or (h.statement_in_paper and h.statement_in_paper.strip())]
            if claim.claim_type == ClaimType.CITED_CLAIM
            else [h for h in trace.hops if (h.passage_text and h.passage_text.strip()) or (h.statement_in_paper and h.statement_in_paper.strip())]
        )
        candidate_hops.sort(key=lambda h: (h.hop, h.from_abstract_only))

        if not candidate_hops:
            reasons: list[str] = []
            if trace.has_paywall_block:
                reasons.append("full text blocked by paywall without sufficient abstract")
            if trace.has_circular_citation:
                reasons.append("circular citation detected in chain")
            if any(h.status == NodeStatus.NOT_FOUND for h in trace.hops):
                reasons.append("reference not found in open scholarly sources")
            reason_str = "; ".join(reasons) if reasons else "insufficient primary evidence text retrieved"

            return EvidenceVerdict(
                claim_id=claim.claim_id,
                verdict=Verdict.UNVERIFIABLE,
                confidence=0.35,
                drift_severity=DriftSeverity.NONE,
                summary=f"Could not verify this claim against primary evidence ({reason_str}).",
                methodology_strength="Unavailable (unverified source)",
                source_quote=None,
                primary_paper_id=primary_hop.paper.paper_id if primary_hop else None,
                drift_timeline=[],
                warnings=_dedupe_warnings(warnings),
            )

        output_lang = "Spanish" if language.strip().lower().startswith("es") else "English"
        evidence_context_parts: list[str] = []
        for idx, hop in enumerate(candidate_hops, start=1):
            passage = (hop.passage_text or hop.statement_in_paper or "").strip()
            source_mode = "ABSTRACT ONLY (partial/secondary node)" if hop.from_abstract_only else "FULL PDF TEXT"
            stmt_line = (
                f"Detected phrasing in this hop: {hop.statement_in_paper}\n"
                if hop.statement_in_paper and hop.statement_in_paper != passage
                else ""
            )
            page_line = (
                f"Page: {hop.passage_bbox.page}\n"
                if hop.passage_bbox is not None
                else ""
            )
            evidence_context_parts.append(
                f"[Source #{idx} | Hop {hop.hop} | paper_id={hop.paper.paper_id} | "
                f"Citation: {hop.citation_label or 'N/A'} | Role: {hop.source_role.value} | Mode: {source_mode}]\n"
                f"Title: {hop.paper.title} ({hop.paper.year or 'N/A'})\n"
                f"Section: {hop.passage_section or 'Unknown'}\n"
                f"{page_line}"
                f"{stmt_line}"
                f"Passage:\n{passage[:1800]}"
            )

        metrics_str = claim.metrics.model_dump_json() if claim.metrics else "None"
        forensic_section = f"\n\n{forensic_context}\n" if forensic_context else ""
        user_prompt = (
            f"OUTPUT LANGUAGE FOR `summary`, `reasoning_steps`, `critical_audit_notes`, `methodology_strength`, and `warnings`: {output_lang}.\n"
            f"AUDITED PAPER (Hop 0): {root_paper.title} ({root_paper.year or 'N/A'})\n"
            f"CLAIM TYPE: {claim.claim_type.value}\n"
            f"ORIGIN SECTION: {claim.source_span.section or 'Unknown'}\n"
            f"EXTRACTED CLAIM: {claim.text}\n"
            f"VERBATIM QUOTE IN AUDITED PAPER: {claim.source_span.quote}\n"
            f"DECLARED METRICS: {metrics_str}\n"
            f"TRACE WARNINGS: {warnings or ['None']}"
            f"{forensic_section}\n\n"
            f"RETRIEVED EVIDENCE ACROSS ALL RESOLVED HOPS ({len(candidate_hops)} sources):\n"
            + "\n\n---\n\n".join(evidence_context_parts)
            + "\n\nCritical instructions:\n"
            "- Evaluate ALL resolved hops (Hop 0..N) shown above plus any deterministic/dataset/code re-analysis context.\n"
            "- If an earlier hop (e.g., Hop 1) directly supports the claim's data and attribution, "
            "do NOT override or invalidate that verdict using the abstract of an unrelated tangential secondary "
            "node: emit `SUPPORTED`, specify its `paper_id` in `supporting_paper_id`, and copy its verbatim passage in `source_quote`.\n"
            "- For `OWN_FINDING`, contrast against Results, Tables, Methods, and any recomputed dataset/code outputs rather than "
            "repeating the exact same Abstract sentence.\n"
            "- When external hops (Hop >= 1) are present, also populate `drift_severity` and `drift_timeline` (one step per hop, "
            "including Hop 0) directly in this response to avoid redundant calls; for `OWN_FINDING`, leave `drift_timeline` empty."
        )

        fallback_hop = primary_hop if (primary_hop in candidate_hops) else candidate_hops[0]

        try:
            llm_result = await self.client.generate_structured(
                system_prompt=_VERIFIER_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                response_model=_LLMVerificationOutput,
                use_strong_model=True,
            )
        except Exception as exc:
            error_reason = str(exc) or exc.__class__.__name__
            return EvidenceVerdict(
                claim_id=claim.claim_id,
                verdict=Verdict.UNVERIFIABLE,
                confidence=0.0,
                drift_severity=DriftSeverity.NONE,
                summary=(
                    "Could not complete verification due to a transient LLM error "
                    f"({error_reason})."
                ),
                methodology_strength="Unavailable (LLM verification error)",
                source_quote=(fallback_hop.passage_text or fallback_hop.statement_in_paper or "")[:360] or None,
                primary_paper_id=fallback_hop.paper.paper_id,
                drift_timeline=[],
                warnings=_dedupe_warnings([*warnings, f"LLM verification error: {error_reason}"]),
            )

        anchor_hop = _select_verdict_anchor_hop(candidate_hops, llm_result, primary_hop)

        final_verdict = llm_result.verdict
        final_confidence = llm_result.confidence
        final_summary = llm_result.summary

        if anchor_hop.from_abstract_only and final_verdict == Verdict.MISATTRIBUTED:
            final_verdict = Verdict.UNVERIFIABLE
            final_confidence = min(final_confidence, 0.45)
            paywall_guard_note = (
                "Degraded from MISATTRIBUTED to UNVERIFIABLE (Cannot be assessed) because only the abstract "
                "was accessible (full PDF paywalled); absence of detail in an abstract does not prove misattribution."
            )
            warnings.append(paywall_guard_note)
            if "cannot be assessed" not in final_summary.lower():
                final_summary = f"{final_summary} [{paywall_guard_note}]"

        drift_severity = llm_result.drift_severity
        drift_timeline = sorted(llm_result.drift_timeline, key=lambda step: step.hop) if llm_result.drift_timeline else []
        need_separate_drift = (
            claim.claim_type == ClaimType.OWN_FINDING
            or (
                any(h.hop >= 1 for h in candidate_hops)
                and not drift_timeline
                and final_verdict in {Verdict.OVERGENERALIZED, Verdict.CONTRADICTED, Verdict.MISATTRIBUTED}
            )
        )
        if need_separate_drift:
            try:
                drift_severity, drift_timeline = await self.analyzer.analyze(
                    claim=claim,
                    root_paper=root_paper,
                    trace=trace,
                )
            except Exception as exc:
                error_reason = str(exc) or exc.__class__.__name__
                warnings.append(f"Drift analysis skipped due to transient LLM error: {error_reason}")

        if anchor_hop.from_abstract_only and final_confidence > 0.70:
            final_confidence = 0.70
            warnings.append("Confidence capped at 0.70 because verification relied on abstract only (full PDF paywalled).")

        merged_warnings = _dedupe_warnings([*warnings, *llm_result.warnings])
        anchor_passage = anchor_hop.passage_text or anchor_hop.statement_in_paper or ""
        source_quote = llm_result.source_quote or (anchor_passage[:360] if anchor_passage else None)
        primary_section, primary_page = _align_internal_passage_location(anchor_hop, source_quote)

        return EvidenceVerdict(
            claim_id=claim.claim_id,
            reasoning_steps=llm_result.reasoning_steps,
            verdict=final_verdict,
            confidence=final_confidence,
            drift_severity=drift_severity,
            summary=final_summary,
            methodology_strength=llm_result.methodology_strength,
            source_quote=source_quote,
            primary_paper_id=anchor_hop.paper.paper_id,
            primary_section=primary_section,
            primary_page=primary_page,
            drift_timeline=drift_timeline,
            warnings=merged_warnings,
        )


evidence_verifier = EvidenceVerifier()
