"""Citation drift ('telephone game') analyzer across multi-hop chains."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from app.domain.enums import ClaimType, DriftSeverity
from app.domain.schemas import DriftStep, ExtractedClaim, PaperMetadata
from app.llm.client import LLMClient, PROMPT_ANALYZE_DRIFT, llm_client
from app.tracing.tracer import ClaimTrace, TraceHop


class _DriftAnalysisResponse(BaseModel):
    """Reasoning-first structured LLM output for multi-hop semantic drift analysis."""

    reasoning_steps: list[str] = Field(
        default_factory=list,
        description="Comparación paso a paso de certeza, población, cifras y alcance entre los saltos ANTES de clasificar drift_severity.",
    )
    drift_severity: DriftSeverity
    drift_timeline: list[DriftStep] = Field(default_factory=list)


class DriftAnalyzer:
    """Analyzes how a scientific claim mutates in certainty or scope across citation hops."""

    def __init__(self, *, client: Optional[LLMClient] = None) -> None:
        self.client = client or llm_client

    @staticmethod
    def _should_analyze(claim: ExtractedClaim, trace: ClaimTrace) -> tuple[bool, list[TraceHop]]:
        """Determine whether there are external traceable hops to run multi-hop drift analysis."""
        if claim.claim_type == ClaimType.OWN_FINDING:
            return False, []

        external_with_text = [
            h for h in trace.hops if h.hop >= 1 and (h.passage_text or h.statement_in_paper)
        ]
        if external_with_text:
            external_with_text.sort(key=lambda h: h.hop)
            return True, external_with_text

        return False, []

    async def analyze(
        self,
        *,
        claim: ExtractedClaim,
        root_paper: PaperMetadata,
        trace: ClaimTrace,
        use_strong_model: bool = False,
    ) -> tuple[DriftSeverity, list[DriftStep]]:
        """Analyze semantic drift across external hops; keep OWN_FINDING strictly to Hop 0."""
        if claim.claim_type == ClaimType.OWN_FINDING:
            internal_hop = next((h for h in trace.hops if h.hop == 0), None)
            ev_section = (
                (internal_hop.passage_section if internal_hop else None)
                or claim.source_span.section
                or "Results/Methods"
            )
            return (
                DriftSeverity.NONE,
                [
                    DriftStep(
                        hop=0,
                        paper_id=root_paper.paper_id,
                        paper_title=root_paper.title,
                        year=root_paper.year,
                        statement_in_paper=claim.source_span.quote,
                        hedge_level="moderate",
                        distortion_note=(
                            f"Internal evidence from the audited study (section: {ev_section}); "
                            "no external citation chain."
                        ),
                    )
                ],
            )

        should_run, relevant_hops = self._should_analyze(claim, trace)
        if not should_run:
            return DriftSeverity.NONE, []

        chain_lines: list[str] = [
            f"HOP 0 (Audited paper) | paper_id={root_paper.paper_id} | "
            f"title='{root_paper.title}' | year={root_paper.year or 'N/A'}\n"
            f"Claim / quote in paper: {claim.source_span.quote}\n"
            f"Section: {claim.source_span.section or 'Unknown'}"
        ]

        for idx, hop in enumerate(relevant_hops, start=1):
            hop_num = hop.hop if hop.hop >= 1 else idx
            text = hop.statement_in_paper or hop.passage_text or ""
            chain_lines.append(
                f"HOP {hop_num} ({hop.source_role.value}) | paper_id={hop.paper.paper_id} | "
                f"title='{hop.paper.title}' | year={hop.paper.year or 'N/A'} | "
                f"section={hop.passage_section or 'Unknown'}\n"
                f"Passage / phrasing in this paper: {text[:1200]}"
            )

        user_prompt = (
            f"AUDITED CLAIM:\n{claim.text}\n\n"
            "TRACED CITATION / EVIDENCE CHAIN:\n"
            + "\n\n---\n\n".join(chain_lines)
            + "\n\nReconstruct `drift_timeline` with one step per hop (including hop 0 and each traced hop) "
            "evaluating `hedge_level` ('cautious', 'moderate', 'absolute') and `distortion_note` in English."
        )

        response = await self.client.generate_structured(
            system_prompt=PROMPT_ANALYZE_DRIFT,
            user_prompt=user_prompt,
            response_model=_DriftAnalysisResponse,
            use_strong_model=use_strong_model,
        )

        timeline = sorted(response.drift_timeline, key=lambda step: step.hop)
        return response.drift_severity, timeline


drift_analyzer = DriftAnalyzer()
