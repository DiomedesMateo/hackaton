"""LLM classifier distinguishing primary empirical evidence from bridge/secondary citations."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from app.domain.enums import SourceRole
from app.domain.schemas import PaperMetadata
from app.llm.client import LLMClient, PROMPT_CLASSIFY_SOURCE, llm_client


class SourceClassification(BaseModel):
    """Structured classification of a cited paper's evidentiary role for a specific claim."""

    source_role: SourceRole
    is_primary_evidence: bool = Field(
        ...,
        description="True si este artículo contiene los datos/experimento/demostración original del hallazgo",
    )
    reasoning: str = Field(..., min_length=5)
    statement_in_paper: str = Field(
        default="",
        description="Cómo formula exactamente este artículo el hallazgo buscado",
    )
    next_cited_labels: list[str] = Field(
        default_factory=list,
        description='Etiquetas de citas inline que este artículo referencia si es puente (ej. ["[14]"])',
    )


class SourceClassifier:
    """Determines whether a traced paper is primary evidence or a bridge citation to follow further."""

    def __init__(self, *, client: Optional[LLMClient] = None) -> None:
        self.client = client or llm_client

    async def classify(
        self,
        *,
        claim_text: str,
        paper: PaperMetadata,
        passages: list[str],
        from_abstract_only: bool = False,
    ) -> SourceClassification:
        """Classify a cited paper's role using the fast LLM model."""
        passages_block = "\n---\n".join(p[:1400] for p in passages[:4] if p.strip())
        if not passages_block:
            return SourceClassification(
                source_role=paper.source_role,
                is_primary_evidence=False,
                reasoning="No se encontraron pasajes relevantes en el texto disponible.",
                statement_in_paper="",
                next_cited_labels=[],
            )

        user_prompt = (
            f"TARGET CLAIM:\n{claim_text}\n\n"
            f"CITED PAPER:\n"
            f"- Title: {paper.title}\n"
            f"- Year: {paper.year or 'Unknown'}\n"
            f"- Venue: {paper.venue or 'Unknown'}\n"
            f"- Initial estimated role: {paper.source_role.value}\n"
            f"- Abstract only available: {'Yes' if from_abstract_only else 'No'}\n\n"
            f"RETRIEVED CANDIDATE PASSAGES:\n{passages_block}\n\n"
            "Determine whether this paper provides primary empirical evidence (`PRIMARY_EMPIRICAL`) "
            "for the target claim or acts as a bridge/review citation (`BRIDGE_CITATION` / `SECONDARY_REVIEW`). "
            "If it cites another work to support the claim, list the exact inline citation labels in `next_cited_labels`."
        )

        result = await self.client.generate_structured(
            system_prompt=PROMPT_CLASSIFY_SOURCE,
            user_prompt=user_prompt,
            response_model=SourceClassification,
            use_strong_model=False,
        )

        result.next_cited_labels = [lbl.strip() for lbl in result.next_cited_labels if lbl and lbl.strip()]
        return result


source_classifier = SourceClassifier()
