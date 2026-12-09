"""Build the 7-section peer-review Dossier and consolidated Collection Summary."""

from __future__ import annotations

import re
from collections import Counter
import logging
from typing import Optional

from pydantic import BaseModel, Field, field_validator

from app.domain.enums import (
    ConfidenceLevel,
    DriftSeverity,
    RecommendationDecision,
    RubricVerdict,
    Verdict,
)
from app.domain.schemas import (
    CollectionCriticalFinding,
    CollectionSummary,
    DataAndCodeCheck,
    DataCodeCheckItem,
    DossierEvidenceCheck,
    EditorialRecommendation,
    EvidenceLocationCitation,
    EvidenceVerdict,
    ExtractedClaim,
    GlobalAuditFinding,
    ReportingGaps,
    ReviewDossier,
    ReviewResult,
)
from app.analysis_runner import build_llm_reanalysis_context
from app.data_profiler import build_llm_datasets_context
from app.effect_size import build_llm_effect_size_context
from app.forensics import build_llm_forensic_context
from app.grounding import _find_best_page, _normalize_text, _quote_similarity_on_page
from app.ingestion.pdf_parser import ParsedDocument, deduplicate_boilerplate_blocks
from app.retraction_check import build_llm_retraction_context
from app.stats_check import build_llm_stats_context
from app.table_text_check import build_llm_table_text_context
from app.llm.client import LLMClient, PROMPT_RED_TEAM_DOSSIER, llm_client

logger = logging.getLogger(__name__)

_FIG_RE = re.compile(r"\b(?:Fig(?:ure|\.)?|Figura)\s*(\d+[A-Za-z]?)\b", re.IGNORECASE)
_TABLE_RE = re.compile(r"\b(?:Table|Tabla)\s*(\d+[A-Za-z]?)\b", re.IGNORECASE)

_VERDICT_TO_RUBRIC: dict[Verdict, RubricVerdict] = {
    Verdict.SUPPORTED: RubricVerdict.VERIFIED,
    Verdict.OVERGENERALIZED: RubricVerdict.CONTRADICTED,
    Verdict.CONTRADICTED: RubricVerdict.CONTRADICTED,
    Verdict.MISATTRIBUTED: RubricVerdict.CONTRADICTED,
    Verdict.RETRACTED: RubricVerdict.CONTRADICTED,
    Verdict.UNVERIFIABLE: RubricVerdict.CANNOT_BE_ASSESSED,
}


def _truncate_words(text: str, max_words: int = 150) -> str:
    words = text.split()
    if len(words) <= max_words:
        return " ".join(words)
    clipped = " ".join(words[:max_words])
    min_cut = int(len(clipped) * 0.55)
    last_sent = max(clipped.rfind(". "), clipped.rfind("! "), clipped.rfind("? "))
    if last_sent >= min_cut:
        return clipped[: last_sent + 1].strip()
    if clipped.endswith((".", "!", "?")):
        return clipped
    return " ".join(words[: max_words - 1]).rstrip(".,;:") + "…"


def _extract_fig_table(text: str) -> tuple[Optional[str], Optional[str]]:
    fig_match = _FIG_RE.search(text)
    tbl_match = _TABLE_RE.search(text)
    fig = f"Figure {fig_match.group(1)}" if fig_match else None
    tbl = f"Table {tbl_match.group(1)}" if tbl_match else None
    return fig, tbl


def _format_citation_short(c: EvidenceLocationCitation) -> str:
    parts = [c.paper_id]
    if c.section:
        parts.append(f"sec. {c.section}")
    if c.page is not None:
        parts.append(f"p. {c.page}")
    if c.figure:
        parts.append(c.figure)
    if c.table:
        parts.append(c.table)
    if c.file_line:
        parts.append(c.file_line)
    return " · ".join(parts)


def build_review_dossier(
    result: ReviewResult,
    *,
    data_and_code_check: Optional[DataAndCodeCheck] = None,
    language: Optional[str] = None,
) -> ReviewDossier:
    """Build the standardized 7-section peer-review dossier with strict traceability."""
    lang = (language or result.language or "en").lower()
    is_en = not lang.startswith("es")
    paper = result.root_paper
    root_paper_id = paper.paper_id if paper else f"root_{result.review_id}"
    title = paper.title if paper else result.review_id

    verdict_by_claim: dict[str, EvidenceVerdict] = {v.claim_id: v for v in result.verdicts}

    if paper and paper.abstract and paper.abstract.strip():
        raw_summary = paper.abstract.strip()
    elif result.claims:
        joined = " ".join(c.text.strip().rstrip(".") + "." for c in result.claims[:4])
        raw_summary = (
            f'"{title}" advances the following core claims: {joined}'
            if is_en
            else f'"{title}" sostiene los siguientes hallazgos principales: {joined}'
        )
    else:
        raw_summary = (
            f'"{title}" was audited with no extractable empirical claims.'
            if is_en
            else f'"{title}" fue auditado sin hallazgos empíricos extraíbles.'
        )
    summary_150 = _truncate_words(raw_summary, 150)

    main_claims = [c.text.strip() for c in result.claims]

    evidence_checks: list[DossierEvidenceCheck] = []
    documented_problems: list[str] = []
    missing_information: list[str] = []
    questions: list[str] = []

    retracted_count = 0
    not_supported_count = 0
    partial_count = 0
    supported_count = 0
    unassessed_count = 0

    for idx, claim in enumerate(result.claims, start=1):
        ev = verdict_by_claim.get(claim.claim_id)
        rubric_v = _VERDICT_TO_RUBRIC.get(ev.verdict, RubricVerdict.CANNOT_BE_ASSESSED) if ev else RubricVerdict.CANNOT_BE_ASSESSED

        if rubric_v == RubricVerdict.VERIFIED:
            supported_count += 1
        elif rubric_v == RubricVerdict.CONTRADICTED:
            if ev and ev.verdict == Verdict.OVERGENERALIZED:
                partial_count += 1
            else:
                not_supported_count += 1
        else:
            unassessed_count += 1

        if ev and ev.verdict == Verdict.RETRACTED:
            retracted_count += 1

        fig, tbl = _extract_fig_table(f"{claim.text} {claim.source_span.quote}")
        claim_page = claim.source_span.bbox.page if claim.source_span.bbox else None
        claim_section = claim.source_span.section or "Body"
        root_citation = EvidenceLocationCitation(
            paper_id=root_paper_id,
            section=claim_section,
            page=claim_page,
            figure=fig,
            table=tbl,
            quote=claim.source_span.quote[:240],
        )
        citations = [root_citation]

        if ev and ev.primary_paper_id and ev.primary_paper_id != root_paper_id:
            citations.append(
                EvidenceLocationCitation(
                    paper_id=ev.primary_paper_id,
                    section=ev.primary_section or "Primary Source",
                    page=ev.primary_page,
                    quote=(ev.source_quote[:240] if ev.source_quote else None),
                )
            )
        elif ev and ev.primary_paper_id == root_paper_id and (
            (ev.primary_page is not None and ev.primary_page != claim_page)
            or (ev.primary_section and ev.primary_section.lower() != claim_section.lower())
        ):
            citations.append(
                EvidenceLocationCitation(
                    paper_id=root_paper_id,
                    section=ev.primary_section or "Results",
                    page=ev.primary_page,
                    quote=(ev.source_quote[:240] if ev.source_quote else None),
                )
            )

        rationale = (
            ev.summary
            if ev and ev.summary
            else ("Verification pending or unavailable." if is_en else "Verificación pendiente o no disponible.")
        )

        evidence_checks.append(
            DossierEvidenceCheck(
                claim_number=idx,
                claim_id=claim.claim_id,
                claim_text=claim.text,
                verdict=rubric_v,
                audit_verdict=ev.verdict if ev else None,
                rationale=rationale,
                citations=citations,
            )
        )

        loc_str = _format_citation_short(root_citation)

        if ev:
            if ev.verdict == Verdict.RETRACTED:
                documented_problems.append(
                    f"[{loc_str}] Claim #{idx} relies on a retracted source ({ev.primary_paper_id or 'cited work'})."
                    if is_en
                    else f"[{loc_str}] El hallazgo #{idx} se apoya en una fuente retractada ({ev.primary_paper_id or 'cita externa'})."
                )
                questions.append(
                    f"Regarding Claim #{idx} ({loc_str}), why does the manuscript rely on a retracted study, and how do conclusions change once removed?"
                    if is_en
                    else f"Respecto al hallazgo #{idx} ({loc_str}), ¿por qué se cita un estudio retractado y cómo cambian las conclusiones al retirarlo?"
                )
            elif ev.verdict in {Verdict.CONTRADICTED, Verdict.MISATTRIBUTED}:
                documented_problems.append(
                    f"[{loc_str}] Claim #{idx} is {ev.verdict.value.lower()} by traced evidence: {ev.summary}"
                    if is_en
                    else f"[{loc_str}] El hallazgo #{idx} presenta inconsistencia ({ev.verdict.value}): {ev.summary}"
                )
                questions.append(
                    f"For Claim #{idx} ({loc_str}), please reconcile the reported statement with the primary source ({ev.primary_paper_id or 'referenced work'})."
                    if is_en
                    else f"En el hallazgo #{idx} ({loc_str}), ¿pueden reconciliar lo afirmado con el texto real de la fuente primaria ({ev.primary_paper_id or 'referencia citada'})?"
                )
            elif ev.verdict == Verdict.OVERGENERALIZED or ev.drift_severity in {
                DriftSeverity.MAJOR_DISTORTION,
                DriftSeverity.REVERSAL,
            }:
                drift_suffix = (
                    f" ({ev.drift_severity.value})"
                    if ev.drift_severity != DriftSeverity.NONE
                    else f": {ev.summary}"
                )
                documented_problems.append(
                    f"[{loc_str}] Claim #{idx} overgeneralizes or drifts from primary evidence{drift_suffix}"
                    if is_en
                    else f"[{loc_str}] El hallazgo #{idx} sobregeneraliza o distorsiona la evidencia primaria{drift_suffix}"
                )
                questions.append(
                    f"In Claim #{idx} ({loc_str}), can the authors qualify the scope/effect size to match the experimental conditions of the underlying evidence?"
                    if is_en
                    else f"En el hallazgo #{idx} ({loc_str}), ¿pueden acotar el alcance o magnitud del efecto a las condiciones reales de la evidencia original?"
                )
            elif ev.verdict == Verdict.UNVERIFIABLE:
                missing_information.append(
                    f"[{loc_str}] Claim #{idx} could not be verified (paywalled or unresolved primary source)."
                    if is_en
                    else f"[{loc_str}] El hallazgo #{idx} no pudo verificarse (fuente bajo paywall o referencia sin resolver)."
                )
                questions.append(
                    f"For Claim #{idx} ({loc_str}), could the authors provide the full citation, exact table/page, or open evidence supporting this statement?"
                    if is_en
                    else f"Para el hallazgo #{idx} ({loc_str}), ¿pueden aportar la referencia exacta o los datos que respaldan esta afirmación?"
                )

        if claim.metrics is None or (
            not claim.metrics.sample_size and not claim.metrics.p_value and not claim.metrics.confidence_interval
        ):
            missing_information.append(
                f"[{loc_str}] Claim #{idx} omits quantitative uncertainty/sample metadata (N, p-value, or CI)."
                if is_en
                else f"[{loc_str}] El hallazgo #{idx} omite metadatos cuantitativos clave (N, p-value o intervalo de confianza)."
            )

    dc_check = data_and_code_check
    if dc_check is None:
        msg = (
            "No external data tables or code scripts were supplied with this manuscript."
            if is_en
            else "No se adjuntaron tablas de datos ni scripts de código con este manuscrito."
        )
        dc_check = DataAndCodeCheck(
            verified=[],
            failed=[],
            could_not_be_run=[
                DataCodeCheckItem(
                    item="Data & code reproduction" if is_en else "Reproducción de datos y código",
                    location=None,
                    details=msg,
                )
            ],
            summary=msg,
        )

    for fail_item in dc_check.failed:
        loc = f"[{fail_item.location}] " if fail_item.location else ""
        documented_problems.append(f"{loc}{fail_item.item}: {fail_item.details}")
        questions.append(
            f"In {fail_item.location or fail_item.item}, please clarify or correct the discrepancy: {fail_item.details}"
            if is_en
            else f"En {fail_item.location or fail_item.item}, ¿pueden aclarar o corregir la discrepancia detectada: {fail_item.details}?"
        )

    if not result.supplements:
        missing_information.append(
            f"[{root_paper_id}] No raw data tables or analysis code were supplied for independent reproducibility verification."
            if is_en
            else f"[{root_paper_id}] No se adjuntaron datos crudos ni código de análisis para verificar reproducibilidad."
        )

    forensic = result.forensic_audit
    severe_forensic_reject = False
    severe_forensic_major = False
    if forensic is not None:
        actionable_alerts = [a for a in forensic.alerts if a.severity in ("medium", "high")]
        has_injection_or_hidden = False
        has_dup_image = False

        for alert in actionable_alerts[:10]:
            loc_str = f" · {alert.location}" if alert.location else ""
            documented_problems.insert(
                0,
                f"[FORENSIC · {alert.severity.upper()} · {alert.type}{loc_str}] {alert.detail}",
            )
            if alert.type == "prompt_injection" or (
                alert.type == "suspicious_metadata" and alert.severity == "high"
            ):
                severe_forensic_reject = True
                has_injection_or_hidden = True
            elif alert.type in {"hidden_text", "duplicate_image", "dangerous_code", "suspicious_metadata"}:
                severe_forensic_major = True
                if alert.type == "hidden_text":
                    has_injection_or_hidden = True
                elif alert.type == "duplicate_image":
                    has_dup_image = True

        if has_injection_or_hidden:
            questions.insert(
                0,
                "Why does the submitted PDF contain hidden text or AI-targeted instructions detected by deterministic forensic inspection?"
                if is_en
                else "¿Por qué el PDF enviado contiene texto oculto o instrucciones dirigidas a revisores de IA detectadas en la auditoría forense?",
            )
        if has_dup_image:
            questions.insert(
                0,
                "Please explain the perceptually duplicated image panels detected across different pages of the manuscript."
                if is_en
                else "¿Pueden explicar la duplicación perceptual de imágenes/paneles detectada entre páginas distintas del manuscrito?",
            )

    stat_audit = result.statistical_audit
    if stat_audit is not None:
        stat_actionable = [a for a in stat_audit.alerts if a.severity in ("medium", "high")]
        for s_alert in stat_actionable[:8]:
            loc_str = f" · {s_alert.location}" if s_alert.location else ""
            documented_problems.insert(
                0,
                f"[STATS · {s_alert.severity.upper()} · {s_alert.type}{loc_str}] {s_alert.detail}",
            )
            if s_alert.severity == "high":
                severe_forensic_major = True
        if stat_actionable:
            questions.insert(
                0,
                "Please clarify or recalculate the statistical inconsistencies (p-values, ratios, or GRIM violations) flagged by deterministic verification."
                if is_en
                else "¿Pueden aclarar o recalcular las inconsistencias estadísticas (p-values, ratios o violaciones GRIM) detectadas en la verificación determinista?",
            )

    retract_audit = result.retraction_audit
    if retract_audit is not None and (retract_audit.retracted_count > 0 or retract_audit.concern_count > 0):
        for r_rec in retract_audit.records:
            if r_rec.status == "retracted":
                documented_problems.insert(
                    0,
                    f"[RETRACTED · {r_rec.source}] DOI:{r_rec.doi} — {r_rec.detail or 'Retracted publication'}",
                )
                severe_forensic_reject = True
            elif r_rec.status == "expression_of_concern":
                documented_problems.insert(
                    0,
                    f"[EXPRESSION_OF_CONCERN · {r_rec.source}] DOI:{r_rec.doi} — {r_rec.detail or 'Expression of concern'}",
                )
                severe_forensic_major = True
        questions.insert(
            0,
            "Why does this manuscript cite retracted or expression-of-concern DOI(s), and how do the conclusions hold if they are removed?"
            if is_en
            else "¿Por qué este manuscrito cita DOI(s) retractados o con expresión de preocupación y cómo cambian las conclusiones al retirarlos?",
        )

    tt_audit = result.table_text_audit
    if tt_audit is not None:
        tt_actionable = [a for a in tt_audit.alerts if a.severity in ("medium", "high")]
        for t_alert in tt_actionable[:6]:
            loc = f"{t_alert.text_location or 'Text'} vs. {t_alert.table_location or 'Table'}"
            documented_problems.insert(
                0,
                f"[TABLE-TEXT · {t_alert.severity.upper()} · {loc}] {t_alert.detail}",
            )
            if t_alert.severity == "high":
                severe_forensic_major = True
        if tt_actionable:
            questions.insert(
                0,
                "Please reconcile the numeric discrepancies between prose sections and the reported tables."
                if is_en
                else "¿Pueden reconciliar las discrepancias numéricas detectadas entre el texto y las tablas del manuscrito?",
            )

    es_audit = result.effect_size_audit
    if es_audit is not None:
        es_flagged = [
            r for r in es_audit.results if r.significant_but_trivial or r.severity in ("medium", "high")
        ]
        for es_item in es_flagged[:6]:
            documented_problems.insert(
                0,
                f"[EFFECT-SIZE · {es_item.claim_or_location}] {es_item.detail}",
            )
            if es_item.significant_but_trivial:
                severe_forensic_major = True

    reanalysis = result.reanalysis_audit
    if reanalysis is not None:
        for cf in reanalysis.code_findings[:6]:
            if cf.severity in ("medium", "high") and cf.category != "dangerous_operation":
                documented_problems.insert(
                    0,
                    f"[CODE-AUDIT · {cf.severity.upper()} · {cf.location}] {cf.detail}",
                )
                if cf.severity == "high":
                    severe_forensic_major = True
        for ex in reanalysis.executions[:4]:
            if ex.status == "failed":
                err_snip = " ".join((ex.stderr or ex.reason or "execution failed").split())[:160]
                documented_problems.insert(
                    0,
                    f"[CODE-RUN · FAILED · {ex.filename}:1] Script execution failed in sandbox: {err_snip}",
                )
                severe_forensic_major = True

    global_findings = list(getattr(result, "global_audit_findings", None) or [])
    figure_audit = getattr(result, "figure_audit", None)
    figure_findings = list(getattr(figure_audit, "findings", None) or []) if figure_audit is not None else []

    critical_global_count = 0
    medium_global_count = 0

    for gf in global_findings[:12]:
        cat_lbl = gf.category.upper().replace("_", "-")
        loc_bits = [f"{root_paper_id} · sec. {gf.section} · p. {gf.page}"]
        if gf.conflicting_location:
            loc_bits.append(f"vs. {gf.conflicting_location}")
        quote_snip = " ".join(gf.verbatim_quote.split())[:140]
        entry = f"[AUDIT · {gf.severity.upper()} · {cat_lbl} · {' '.join(loc_bits)}] {gf.problem} (Quote: \"{quote_snip}\")"
        if entry not in documented_problems:
            documented_problems.append(entry)
        if gf.author_question and gf.author_question not in questions:
            questions.append(gf.author_question)
        if gf.severity == "high":
            critical_global_count += 1
        else:
            medium_global_count += 1

    for ff in figure_findings[:8]:
        loc_str = f"{root_paper_id} · {ff.figure_label} · p. {ff.figure_page}"
        if ff.text_page is not None and ff.text_page != ff.figure_page:
            loc_str += f" vs. text p. {ff.text_page}"
        quote_part = f' (Text: "{ff.verbatim_text_quote[:120]}")' if ff.verbatim_text_quote else ""
        entry = (
            f"[VISION · {ff.severity.upper()} · {ff.issue_type.upper()} · {loc_str}] "
            f"{ff.problem} [Visual: {ff.visual_evidence[:160]}]{quote_part}"
        )
        if entry not in documented_problems:
            documented_problems.append(entry)
        if ff.author_question and ff.author_question not in questions:
            questions.append(ff.author_question)
        if ff.severity == "high":
            critical_global_count += 1
        else:
            medium_global_count += 1

    if not questions:
        questions.append(
            f"Could the authors share the analysis code and underlying datasets for {root_paper_id} to enable full computational reproduction?"
            if is_en
            else f"¿Pueden compartir el código de análisis y los datasets de {root_paper_id} para permitir la reproducción computacional completa?"
        )

    has_claims = len(result.claims) > 0
    score = result.overall_fidelity_score if result.overall_fidelity_score is not None else 0.0
    total_c = max(len(result.claims), 1)
    assessed_ratio = (total_c - unassessed_count) / total_c if has_claims else 0.0

    global_note_en = (
        f"; {critical_global_count} critical + {medium_global_count} moderate manuscript/figure audit finding(s)"
        if (critical_global_count or medium_global_count)
        else ""
    )
    global_note_es = (
        f"; {critical_global_count} hallazgo(s) crítico(s) y {medium_global_count} moderado(s) en auditoría global/visual"
        if (critical_global_count or medium_global_count)
        else ""
    )

    if (
        not has_claims
        and not severe_forensic_reject
        and not severe_forensic_major
        and critical_global_count == 0
        and medium_global_count == 0
        and len(dc_check.failed) == 0
    ):
        decision = RecommendationDecision.MINOR_REVISION
        justification = (
            "No empirical claims could be extracted or assessed from this submission (e.g., scanned PDF or unavailable LLM); "
            "deterministic checks were run where possible and claims remain Cannot be assessed."
            if is_en
            else "No se pudieron extraer ni evaluar hallazgos empíricos de este envío (ej. PDF escaneado o LLM no disponible); "
            "los hallazgos permanecen como Cannot be assessed."
        )
        conf_pct = 25
        conf_level = ConfidenceLevel.LOW
    elif (
        severe_forensic_reject
        or retracted_count > 0
        or not_supported_count >= 2
        or critical_global_count >= 2
        or (not_supported_count >= 1 and critical_global_count >= 1)
        or (has_claims and score < 45)
    ):
        decision = RecommendationDecision.REJECT
        forensic_note = (
            " Critical forensic/security integrity alert (prompt injection, retracted source, or dangerous PDF actions)."
            if (severe_forensic_reject and is_en)
            else " Alerta crítica de integridad forense/seguridad (prompt injection, fuente retractada o acciones peligrosas en PDF)."
            if severe_forensic_reject
            else ""
        )
        justification = (
            f"Critical evidentiary or methodological failures detected ({retracted_count} retracted, {not_supported_count} contradicted{global_note_en}; fidelity {score}/100).{forensic_note}"
            if is_en
            else f"Se detectaron fallos críticos de evidencia o metodología ({retracted_count} retractados, {not_supported_count} contradichos{global_note_es}; fidelidad {score}/100).{forensic_note}"
        )
        avg_verdict_conf = (
            sum(v.confidence for v in result.verdicts) / len(result.verdicts) if result.verdicts else 0.7
        )
        conf_pct = int(round(max(25.0, min(98.0, (0.6 * avg_verdict_conf + 0.4 * max(assessed_ratio, 0.5 if critical_global_count >= 2 else 0.0)) * 100))))
        conf_level = ConfidenceLevel.HIGH if conf_pct >= 78 else ConfidenceLevel.MEDIUM if conf_pct >= 55 else ConfidenceLevel.LOW
    elif (
        severe_forensic_major
        or not_supported_count >= 1
        or critical_global_count >= 1
        or medium_global_count >= 2
        or partial_count >= 2
        or len(dc_check.failed) > 0
        or (has_claims and score < 70)
    ):
        decision = RecommendationDecision.MAJOR_REVISION
        forensic_note = (
            " Deterministic forensic/statistical/code alerts require formal resolution."
            if (severe_forensic_major and is_en)
            else " Alertas deterministas forenses, estadísticas o de código requieren aclaración formal."
            if severe_forensic_major
            else ""
        )
        score_label = f"{score}/100" if (has_claims or critical_global_count or medium_global_count) else "N/A (deterministic audit)"
        justification = (
            f"Substantial evidentiary or reporting revisions required ({not_supported_count + partial_count} contradicted{global_note_en}; fidelity {score_label}).{forensic_note}"
            if is_en
            else f"Requiere revisiones mayores de evidencia o reporte ({not_supported_count + partial_count} contradichos{global_note_es}; fidelidad {score_label}).{forensic_note}"
        )
        avg_verdict_conf = (
            sum(v.confidence for v in result.verdicts) / len(result.verdicts) if result.verdicts else 0.5
        )
        conf_pct = int(round(max(25.0, min(98.0, (0.6 * avg_verdict_conf + 0.4 * assessed_ratio) * 100))))
        conf_level = ConfidenceLevel.HIGH if conf_pct >= 78 else ConfidenceLevel.MEDIUM if conf_pct >= 55 else ConfidenceLevel.LOW
    elif partial_count >= 1 or medium_global_count >= 1 or unassessed_count > 0 or score < 88:
        decision = RecommendationDecision.MINOR_REVISION
        justification = (
            f"Most claims are verified ({supported_count}/{len(result.claims)}), with minor qualifications or unassessed items to clarify{global_note_en} (fidelity {score}/100)."
            if is_en
            else f"La mayoría de hallazgos están verificados ({supported_count}/{len(result.claims)}), con matices menores o detalles faltantes por aclarar{global_note_es} (fidelidad {score}/100)."
        )
        avg_verdict_conf = (
            sum(v.confidence for v in result.verdicts) / len(result.verdicts) if result.verdicts else 0.5
        )
        conf_pct = int(round(max(25.0, min(98.0, (0.6 * avg_verdict_conf + 0.4 * assessed_ratio) * 100))))
        conf_level = ConfidenceLevel.HIGH if conf_pct >= 78 else ConfidenceLevel.MEDIUM if conf_pct >= 55 else ConfidenceLevel.LOW
    else:
        decision = RecommendationDecision.ACCEPT
        justification = (
            f"All audited claims are consistently verified by traceable evidence (fidelity {score}/100)."
            if is_en
            else f"Todos los hallazgos auditados están verificados de forma consistente por evidencia trazable (fidelidad {score}/100)."
        )
        avg_verdict_conf = (
            sum(v.confidence for v in result.verdicts) / len(result.verdicts) if result.verdicts else 0.5
        )
        conf_pct = int(round(max(25.0, min(98.0, (0.6 * avg_verdict_conf + 0.4 * assessed_ratio) * 100))))
        conf_level = ConfidenceLevel.HIGH if conf_pct >= 78 else ConfidenceLevel.MEDIUM if conf_pct >= 55 else ConfidenceLevel.LOW

    return ReviewDossier(
        summary=summary_150,
        main_claims=main_claims,
        evidence_check=evidence_checks,
        data_and_code_check=dc_check,
        reporting_gaps=ReportingGaps(
            documented_problems=documented_problems[:28],
            missing_information=missing_information[:20],
        ),
        questions_for_authors=questions[:15],
        recommendation=EditorialRecommendation(
            decision=decision,
            confidence_level=conf_level,
            confidence_percent=conf_pct,
            justification=justification,
        ),
        language="en" if is_en else "es",
    )


class _RedTeamClaimDowngrade(BaseModel):
    """Single Verified claim flagged during Devil's Advocate red-teaming."""

    claim_id: str
    new_verdict: RubricVerdict = Field(
        ...,
        description='Must be "Contradicted" or "Cannot be assessed"',
    )
    granularity: Optional[str] = Field(
        default=None,
        description='Optional sub-classification: "CONTRADICTED", "OVERGENERALIZED", or "UNVERIFIABLE"',
    )
    conflicting_locations: str = Field(
        ...,
        description='Exact colliding locations taken ONLY from `[p. N]` / Table / `file:line` markers shown in context (NEVER guess a page number)',
    )
    documented_problem: str = Field(..., min_length=10)
    author_question: Optional[str] = None

    @field_validator("new_verdict", mode="before")
    @classmethod
    def _coerce_new_verdict(cls, v: object) -> object:
        from app.domain.schemas import _normalize_rubric_verdict

        return _normalize_rubric_verdict(v)


class _RedTeamAuditOutput(BaseModel):
    """Reasoning-first schema for the Devil's Advocate red-teaming & global audit pass."""

    reasoning_steps: list[str] = Field(
        default_factory=list,
        description=(
            "MANDATORY FIRST: skeptical review of each Verified claim AND manuscript-wide check "
            "for experimental design confounding, statistical fallacies, table-text contradictions "
            "(including Background/Methods), textbook factual errors, and bibliographic anomalies."
        ),
    )
    critical_audit_notes: str = Field(
        default="",
        description="Adversarial synthesis before emitting downgrades or global_findings.",
    )
    concise_summary: Optional[str] = Field(
        default=None,
        description="Optional <=130-word neutral summary in the requested output language ONLY if the manuscript Abstract is in a different language or contains boilerplate; otherwise null.",
    )
    downgrades: list[_RedTeamClaimDowngrade] = Field(default_factory=list)
    global_findings: list[GlobalAuditFinding] = Field(
        default_factory=list,
        description="Strictly grounded manuscript-wide flaws (each with exact page, section, and original-language verbatim_quote). Empty list for sound papers.",
    )


_MISSING_CONTEXT_DOWNGRADE_RE = re.compile(
    r"(?:"
    r"no\s+(?:aparece|figura|est[aá]\s+presente|incluye)\s+(?:ninguna\s+referencia|en\s+el\s+(?:texto|fragmento|contexto|recorte)\s+(?:provisto|proporcionado|suministrado))"
    r"|(?:ausente|omitid[oa]|no\s+est[aá]\s+presente)\s+en\s+el\s+(?:fragmento|texto|contexto|recorte)"
    r"|omisi[oó]n\s+de\s+la\s+secci[oó]n"
    r"|not\s+(?:present|included|found)\s+in\s+the\s+provided\s+(?:text|snippet|context|excerpt)"
    r"|missing\s+from\s+the\s+provided\s+(?:text|snippet|context|excerpt)"
    r")",
    re.IGNORECASE,
)

_CLONED_REF_PAGINATION_RE = re.compile(r",\s*(\d{1,4}\s*,\s*\d{1,5}\s*[-–]\s*\d{1,5})\s*\.?\s*$")


def _detect_cloned_reference_pagination(
    parsed_doc: Optional[ParsedDocument],
    *,
    is_en: bool = True,
) -> list[GlobalAuditFinding]:
    """Deterministically detect >= 4 distinct bibliography entries sharing identical volume & page ranges."""
    if parsed_doc is None or not parsed_doc.references:
        return []

    by_sig: dict[str, list[str]] = {}
    for ref in parsed_doc.references:
        m = _CLONED_REF_PAGINATION_RE.search(ref.raw_text.strip())
        if not m:
            continue
        sig = re.sub(r"\s+", " ", m.group(1)).replace("–", "-")
        by_sig.setdefault(sig, []).append(ref.raw_text.strip())

    ref_page: Optional[int] = None
    for blk in parsed_doc.blocks:
        if blk.section == "References":
            ref_page = blk.bbox.page
            break
    if ref_page is None:
        ref_page = max(parsed_doc.page_count, 1)

    findings: list[GlobalAuditFinding] = []
    for sig, entries in by_sig.items():
        if len(entries) < 4:
            continue
        distinct_heads = {e[:28].lower() for e in entries}
        if len(distinct_heads) < 4:
            continue
        sample_quote = entries[0][:160]
        findings.append(
            GlobalAuditFinding(
                category="bibliographic_anomaly",
                severity="medium",
                page=ref_page,
                section="References",
                verbatim_quote=sample_quote,
                conflicting_location=f"References, p. {ref_page}",
                problem=(
                    f"{len(entries)} distinct references share the exact same volume and page range ('{sig}'), "
                    "a strong indicator of copy-pasted or fabricated bibliography metadata."
                    if is_en
                    else f"{len(entries)} referencias distintas comparten exactamente el mismo volumen y rango de páginas ('{sig}'), "
                    "indicio sólido de bibliografía copiada o fabricada."
                ),
                author_question=(
                    f"In References (p. {ref_page}), why do {len(entries)} distinct cited articles share the exact same volume and page range ({sig})?"
                    if is_en
                    else f"En Referencias (p. {ref_page}), ¿por qué {len(entries)} artículos distintos comparten exactamente el mismo volumen y páginas ({sig})?"
                ),
            )
        )
    return findings


def _ground_global_findings(
    findings: list[GlobalAuditFinding],
    parsed_doc: Optional[ParsedDocument],
) -> list[GlobalAuditFinding]:
    """Verify every GlobalAuditFinding's verbatim_quote and page against the PDF; drop ungrounded items."""
    if not findings:
        return []
    if parsed_doc is None:
        return []

    pages_text = dict(parsed_doc.pages_text) if parsed_doc.pages_text else {}
    if not pages_text and parsed_doc.blocks:
        for blk in parsed_doc.blocks:
            p = blk.bbox.page
            pages_text[p] = f"{pages_text.get(p, '')}\n{blk.text}".strip()
    if not pages_text:
        return []

    total_pages = max(pages_text.keys())
    norm_pages = {p: _normalize_text(txt) for p, txt in pages_text.items()}

    grounded: list[GlobalAuditFinding] = []
    seen_keys: set[tuple[int, str]] = set()
    for gf in findings:
        quote = (gf.verbatim_quote or "").strip()
        if len(quote) < 6:
            continue
        norm_q = _normalize_text(quote)
        verified_page: Optional[int] = None

        if 1 <= gf.page <= total_pages:
            if _quote_similarity_on_page(norm_q, norm_pages.get(gf.page, "")) >= 0.72:
                verified_page = gf.page

        if verified_page is None:
            bp, bs = _find_best_page(norm_q, norm_pages)
            if bp is not None and bs >= 0.78:
                verified_page = bp

        if verified_page is None:
            continue

        conf_loc = gf.conflicting_location
        if conf_loc and total_pages > 0:
            bad_page = any(
                int(m.group(1)) < 1 or int(m.group(1)) > total_pages
                for m in re.finditer(r"\b(?:p\.|pp\.|page|p[aá]g\.)\s*(\d{1,4})\b", conf_loc, re.IGNORECASE)
            )
            if bad_page:
                conf_loc = None

        dedup_key = (verified_page, norm_q[:60])
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        grounded.append(gf.model_copy(update={"page": verified_page, "conflicting_location": conf_loc}))

    return grounded


def _find_supporting_block_text(parsed_doc: Optional[ParsedDocument], claim: Optional[ExtractedClaim]) -> Optional[str]:
    """Return the full paragraph block containing a claim's bbox so red-team sees exact local context."""
    if parsed_doc is None or claim is None or claim.source_span.bbox is None:
        return None
    bbox = claim.source_span.bbox
    for blk in parsed_doc.blocks:
        if blk.bbox.page != bbox.page:
            continue
        if (
            blk.bbox.y0 - 2.0 <= bbox.y0
            and bbox.y1 <= blk.bbox.y1 + 2.0
            and blk.bbox.x0 - 4.0 <= bbox.x0
            and bbox.x1 <= blk.bbox.x1 + 4.0
        ):
            return " ".join(blk.text.split())[:1000]
    return None


async def red_team_review_result(
    result: ReviewResult,
    parsed_doc: Optional[ParsedDocument] = None,
    *,
    client: Optional[LLMClient] = None,
    language: Optional[str] = None,
) -> ReviewResult:
    """Devil's Advocate (Red-Teaming) second pass over Verified claims + grounded global manuscript audit."""
    if result.dossier is None:
        return result

    supported_checks = [
        ec for ec in result.dossier.evidence_check if ec.verdict == RubricVerdict.VERIFIED
    ]
    if not supported_checks and parsed_doc is None:
        return result

    active_client = client or llm_client
    lang = (language or result.language or "en").lower()
    is_en = not lang.startswith("es")
    root_paper_id = result.root_paper.paper_id if result.root_paper else None

    claim_by_id = {c.claim_id: c for c in result.claims}
    verdict_by_claim = {v.claim_id: v for v in result.verdicts}

    claims_block_lines: list[str] = []
    for ec in supported_checks:
        locs = "; ".join(_format_citation_short(c) for c in ec.citations)
        raw_claim = claim_by_id.get(ec.claim_id)
        raw_verdict = verdict_by_claim.get(ec.claim_id)
        quote_line = (
            f"\n  Verbatim PDF quote: {raw_claim.source_span.quote[:360]!r}"
            if (raw_claim and raw_claim.source_span.quote)
            else ""
        )
        block_excerpt = _find_supporting_block_text(parsed_doc, raw_claim)
        block_line = f"\n  Surrounding paragraph in PDF: {block_excerpt}" if block_excerpt else ""
        ev_quote_line = (
            f"\n  Verified evidence quote: {raw_verdict.source_quote[:320]!r}"
            if (raw_verdict and raw_verdict.source_quote)
            else ""
        )
        claims_block_lines.append(
            f"- {ec.claim_id} (#{ec.claim_number}) [{locs}]: {ec.claim_text}\n"
            f"  Current rationale: {ec.rationale}"
            f"{quote_line}{block_line}{ev_quote_line}"
        )

    manuscript_snippets: list[str] = []
    if parsed_doc is not None:
        excluded_secs = {"Acknowledgments"}
        if parsed_doc.blocks:
            clean_blocks, _removed_bp = deduplicate_boilerplate_blocks(parsed_doc.blocks)
            sec_blocks: dict[str, list[str]] = {}
            sec_order: list[str] = []
            for blk in clean_blocks:
                if blk.section in excluded_secs:
                    continue
                if blk.section not in sec_blocks:
                    sec_blocks[blk.section] = []
                    sec_order.append(blk.section)
                sec_blocks[blk.section].append(f"[p. {blk.bbox.page}] {blk.text}")
            for sec in sec_order[:12]:
                cap = 2600 if sec == "References" else 5200
                joined_sec = "\n".join(sec_blocks[sec]).strip()
                if joined_sec:
                    manuscript_snippets.append(f"### {sec}\n{joined_sec[:cap]}")
        else:
            for sec, txt in parsed_doc.sections.items():
                if sec in excluded_secs or not (txt or "").strip():
                    continue
                cap = 2600 if sec == "References" else 5200
                manuscript_snippets.append(f"### {sec}\n{txt.strip()[:cap]}")
        for idx, tbl in enumerate(parsed_doc.tables[:8], start=1):
            manuscript_snippets.append(f"### Table {idx} (p. {tbl.page})\n{tbl.markdown[:1400]}")

    det_blocks = [
        b
        for b in (
            build_llm_forensic_context(result.forensic_audit),
            build_llm_stats_context(result.statistical_audit),
            build_llm_table_text_context(result.table_text_audit, language=lang),
            build_llm_effect_size_context(result.effect_size_audit, language=lang),
            build_llm_datasets_context(result.dataset_profiles, language=lang),
            build_llm_reanalysis_context(result.reanalysis_audit),
            build_llm_retraction_context(result.retraction_audit),
        )
        if b
    ]
    if result.figure_audit is not None and result.figure_audit.findings:
        fig_lines = ["=== ALREADY FLAGGED VISUAL FIGURE DEFECTS (DO NOT DUPLICATE) ==="]
        for ff in result.figure_audit.findings[:6]:
            fig_lines.append(f"- {ff.figure_label} (p. {ff.figure_page}): {ff.problem}")
        det_blocks.append("\n".join(fig_lines))

    forensic_block = "\n\n" + "\n\n".join(det_blocks) if det_blocks else ""
    claims_section = (
        "CLAIMS CURRENTLY MARKED `Verified` TO INTERROGATE:\n" + "\n".join(claims_block_lines)
        if claims_block_lines
        else "CLAIMS CURRENTLY MARKED `Verified`: None (focus on grounded `global_findings` if objective defects exist)."
    )
    user_prompt = (
        f"LANGUAGE FOR OUTPUT: {'English' if is_en else 'Spanish'}\n"
        f"PAPER: {result.root_paper.title if result.root_paper else result.review_id}\n\n"
        f"{claims_section}"
        + ("\n\nMANUSCRIPT CONTEXT (boilerplate-deduplicated, page-tagged with `[p. N]`):\n" + "\n\n".join(manuscript_snippets) if manuscript_snippets else "")
        + forensic_block
        + "\n\n1. Interrogate every `Verified` claim above and downgrade ONLY if there is a real flaw.\n"
        "2. Scan ALL sections (Abstract, Introduction, Background, Methods, Results, Discussion, Limitations, "
        "Conclusions, Tables, and References) for objective, serious manuscript-wide flaws not already covered "
        "by claim downgrades, and report them in `global_findings` with exact integer `page`, `section`, and "
        "original-language `verbatim_quote` copied word-for-word from the text above.\n"
        "3. For a valid, honest peer-reviewed paper, return `downgrades = []` and `global_findings = []`.\n"
        "4. CRITICAL TRACEABILITY RULE: NEVER invent or guess a page number or paraphrase `verbatim_quote`."
    )

    red_team_out: Optional[_RedTeamAuditOutput] = None
    try:
        red_team_out = await active_client.generate_structured(
            system_prompt=PROMPT_RED_TEAM_DOSSIER,
            user_prompt=user_prompt,
            response_model=_RedTeamAuditOutput,
            use_strong_model=True,
        )
    except Exception as exc:
        logger.debug("Devil's Advocate red-team pass skipped due to LLM error: %s", exc)

    downgrade_map: dict[str, _RedTeamClaimDowngrade] = {}
    llm_global_findings: list[GlobalAuditFinding] = []
    concise_summary: Optional[str] = None

    if red_team_out is not None:
        downgrade_map = {
            d.claim_id: d
            for d in red_team_out.downgrades
            if d.new_verdict in {RubricVerdict.CONTRADICTED, RubricVerdict.CANNOT_BE_ASSESSED}
            and not _MISSING_CONTEXT_DOWNGRADE_RE.search(d.documented_problem or "")
        }
        llm_global_findings = list(red_team_out.global_findings or [])
        if red_team_out.concise_summary and len(red_team_out.concise_summary.strip()) >= 30:
            concise_summary = _truncate_words(red_team_out.concise_summary.strip(), 150)

    det_bib_findings = _detect_cloned_reference_pagination(parsed_doc, is_en=is_en)
    combined_global = _ground_global_findings(llm_global_findings + det_bib_findings, parsed_doc)

    if not downgrade_map and not combined_global and not concise_summary:
        return result

    for cid, dg in downgrade_map.items():
        ev = verdict_by_claim.get(cid)
        if ev is not None and ev.verdict == Verdict.SUPPORTED:
            gran = (dg.granularity or "").strip().upper()
            if dg.new_verdict == RubricVerdict.CANNOT_BE_ASSESSED or gran == "UNVERIFIABLE":
                ev.verdict = Verdict.UNVERIFIABLE
            elif gran == "OVERGENERALIZED":
                ev.verdict = Verdict.OVERGENERALIZED
            else:
                ev.verdict = Verdict.CONTRADICTED
            ev.warnings.append(
                f"Red-team ({dg.conflicting_locations}): {dg.documented_problem}"
            )
            ev.summary = f"{ev.summary} [Red-team: {dg.documented_problem}]"

    if combined_global:
        existing_gf = list(result.global_audit_findings or [])
        existing_keys = {(g.page, _normalize_text(g.verbatim_quote)[:60]) for g in existing_gf}
        for gf in combined_global:
            k = (gf.page, _normalize_text(gf.verbatim_quote)[:60])
            if k not in existing_keys:
                existing_gf.append(gf)
                existing_keys.add(k)
        result.global_audit_findings = existing_gf

    from app.verification.verifier import compute_overall_fidelity_score

    fig_findings = (
        result.figure_audit.findings
        if (result.figure_audit is not None and result.figure_audit.findings)
        else []
    )
    if result.verdicts or result.global_audit_findings or fig_findings:
        result.overall_fidelity_score = compute_overall_fidelity_score(
            result.verdicts,
            root_paper_id=root_paper_id,
            global_findings=result.global_audit_findings,
            figure_findings=fig_findings,
            has_supplements=bool(result.supplements),
        )
    rebuilt = build_review_dossier(
        result,
        data_and_code_check=result.dossier.data_and_code_check,
        language=lang,
    )
    if concise_summary:
        rebuilt.summary = concise_summary
    for dg in downgrade_map.values():
        entry = f"[{dg.conflicting_locations}] {dg.documented_problem}"
        if entry not in rebuilt.reporting_gaps.documented_problems:
            rebuilt.reporting_gaps.documented_problems.insert(0, entry)
        if dg.author_question and dg.author_question not in rebuilt.questions_for_authors:
            rebuilt.questions_for_authors.insert(0, dg.author_question)

    result.dossier = rebuilt
    return result


def build_collection_summary(
    reviews: list[ReviewResult],
    *,
    language: str = "en",
) -> CollectionSummary:
    """Aggregate dossiers across a collection of audited papers and build collection_summary.md."""
    lang = "es" if language.lower().startswith("es") else "en"
    is_en = lang == "en"

    rec_counter: Counter[str] = Counter()
    verdict_counter: Counter[str] = Counter()
    gap_themes: Counter[str] = Counter()
    critical_findings: list[CollectionCriticalFinding] = []
    review_ids: list[str] = []

    for rev in reviews:
        review_ids.append(rev.review_id)
        dossier = rev.dossier or build_review_dossier(rev, language=lang)
        paper_id = rev.root_paper.paper_id if rev.root_paper else f"root_{rev.review_id}"
        paper_title = rev.root_paper.title if rev.root_paper else rev.review_id

        rec_counter[dossier.recommendation.decision.value] += 1

        for ec in dossier.evidence_check:
            verdict_counter[ec.verdict.value] += 1
            if ec.verdict == RubricVerdict.CONTRADICTED:
                loc = _format_citation_short(ec.citations[0]) if ec.citations else paper_id
                critical_findings.append(
                    CollectionCriticalFinding(
                        paper_id=paper_id,
                        review_id=rev.review_id,
                        paper_title=paper_title,
                        claim_id=ec.claim_id,
                        verdict=ec.verdict,
                        summary=ec.rationale[:220],
                        location=loc,
                    )
                )

        if dossier.reporting_gaps.documented_problems:
            gap_themes[
                "Documented citation or scope distortions"
                if is_en
                else "Distorsiones documentadas de cita o alcance"
            ] += len(dossier.reporting_gaps.documented_problems)
        if dossier.reporting_gaps.missing_information:
            gap_themes[
                "Missing quantitative metadata or unverified paywalled sources"
                if is_en
                else "Metadatos cuantitativos faltantes o fuentes bajo paywall"
            ] += len(dossier.reporting_gaps.missing_information)
        if not rev.supplements:
            gap_themes[
                "Papers without attached raw data or reproduction code"
                if is_en
                else "Artículos sin datos crudos ni código de reproducción adjunto"
            ] += 1

    recurring_patterns = [
        f"{theme} ({count})" for theme, count in gap_themes.most_common(6)
    ]

    total = len(reviews)
    exec_summary = (
        f"Audited {total} paper(s) across the collection. Recommendations: "
        + (", ".join(f"{k}: {v}" for k, v in rec_counter.items()) or "none")
        + f". Identified {len(critical_findings)} critical or partially supported finding(s) requiring attention."
        if is_en
        else f"Se auditaron {total} artículo(s) en la colección. Recomendaciones: "
        + (", ".join(f"{k}: {v}" for k, v in rec_counter.items()) or "ninguna")
        + f". Se identificaron {len(critical_findings)} hallazgo(s) críticos o parcialmente soportados que requieren atención."
    )

    md_lines: list[str] = [
        "# Collection Review Summary" if is_en else "# Resumen Consolidado de la Colección",
        "",
        exec_summary,
        "",
        "## Recommendation Distribution" if is_en else "## Distribución de Recomendaciones",
    ]
    for decision, count in rec_counter.items():
        md_lines.append(f"- **{decision}:** {count}")

    md_lines.extend(["", "## Evidence Verdict Distribution" if is_en else "## Distribución de Veredictos"])
    for v_name, count in verdict_counter.items():
        md_lines.append(f"- **{v_name}:** {count}")

    md_lines.extend(["", "## Recurring Patterns & Gaps" if is_en else "## Patrones Recurrentes y Brechas"])
    if recurring_patterns:
        for pat in recurring_patterns:
            md_lines.append(f"- {pat}")
    else:
        md_lines.append("- None detected." if is_en else "- Sin patrones recurrentes detectados.")

    md_lines.extend(["", "## Critical Findings (Traceable)" if is_en else "## Hallazgos Críticos Trazables"])
    if critical_findings:
        for cf in critical_findings[:25]:
            md_lines.append(
                f"- **`{cf.paper_id}`** (*{cf.paper_title}*) — **{cf.verdict.value}** "
                f"[{cf.location}]: {cf.summary}"
            )
    else:
        md_lines.append("- No critical findings flagged." if is_en else "- Sin hallazgos críticos registrados.")

    markdown = "\n".join(md_lines).strip() + "\n"

    return CollectionSummary(
        total_papers=total,
        review_ids=review_ids,
        recommendation_distribution=dict(rec_counter),
        verdict_distribution=dict(verdict_counter),
        recurring_patterns=recurring_patterns,
        critical_findings=critical_findings[:25],
        executive_summary=exec_summary,
        markdown=markdown,
        language=lang,
    )
