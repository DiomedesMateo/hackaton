"""Export complete SciTrace scientific audit results and 7-section Dossiers as Markdown and JSON."""

from __future__ import annotations

from collections import Counter
from typing import Any

from app.domain.schemas import EvidenceVerdict, ExtractedClaim, ReviewResult
from app.reporting.dossier_builder import build_review_dossier


def _escape_md_cell(text: str, max_len: int = 480) -> str:
    cleaned = " ".join(text.split()).replace("|", "\\|")
    if len(cleaned) <= max_len:
        return cleaned
    marker = "[Grounding check:"
    marker_idx = cleaned.find(marker)
    if marker_idx != -1:
        end_idx = cleaned.find("]", marker_idx)
        tag = cleaned[marker_idx : end_idx + 1] if end_idx != -1 else cleaned[marker_idx:]
        prefix = cleaned[:marker_idx].rstrip()
        budget = max_len - len(tag) - 2
        if budget >= 20:
            return f"{prefix[:budget].rstrip()}… {tag}"
        return tag[:max_len]
    return cleaned[: max_len - 1].rstrip() + "…"


def build_markdown_report(result: ReviewResult) -> str:
    """Build a human-readable auditable Markdown dossier with all 7 required sections."""
    paper = result.root_paper
    paper_id = paper.paper_id if paper else f"root_{result.review_id}"
    title = paper.title if paper else f"Review {result.review_id}"
    authors = ", ".join(paper.authors[:8]) if (paper and paper.authors) else "N/A"
    if paper and len(paper.authors) > 8:
        authors += f" (+{len(paper.authors) - 8})"

    dossier = result.dossier or build_review_dossier(result)
    verdict_by_claim: dict[str, EvidenceVerdict] = {v.claim_id: v for v in result.verdicts}
    claim_by_id: dict[str, ExtractedClaim] = {c.claim_id: c for c in result.claims}

    lines: list[str] = [
        f"# Review Dossier — {title}",
        "",
        f"- **Paper ID:** `{paper_id}` | **Review ID:** `{result.review_id}`",
        f"- **Authors:** {authors} | **Year:** {paper.year if (paper and paper.year) else 'N/A'}",
        f"- **DOI:** {paper.doi if (paper and paper.doi) else 'N/A'} | **arXiv:** {paper.arxiv_id if (paper and paper.arxiv_id) else 'N/A'}",
        f"- **Fidelity Score:** **{result.overall_fidelity_score if result.overall_fidelity_score is not None else 'N/A'}/100**",
    ]

    if result.error:
        lines.extend(["", f"> **Error:** {result.error}"])

    lines.extend(["", "## 1. Summary", "", dossier.summary])

    lines.extend(["", "## 2. Main Claims", ""])
    if dossier.main_claims:
        for idx, claim_text in enumerate(dossier.main_claims, start=1):
            lines.append(f"{idx}. {claim_text}")
    else:
        lines.append("1. No extractable empirical claims.")

    lines.extend(
        [
            "",
            "## 3. Evidence Check",
            "",
            "| # | Claim ID | Verdict | Location & Paper ID | Rationale |",
            "| --- | --- | --- | --- | --- |",
        ]
    )
    for ec in dossier.evidence_check:
        loc_parts = []
        for cit in ec.citations:
            bits = [f"`{cit.paper_id}`"]
            if cit.section:
                bits.append(f"sec. {cit.section}")
            if cit.page is not None:
                bits.append(f"p. {cit.page}")
            if cit.figure:
                bits.append(cit.figure)
            if cit.table:
                bits.append(cit.table)
            if cit.file_line:
                bits.append(f"`{cit.file_line}`")
            loc_parts.append(" · ".join(bits))
        loc_cell = "; ".join(loc_parts) if loc_parts else f"`{paper_id}`"
        verdict_cell = f"**{ec.verdict.value}**"
        if ec.audit_verdict and ec.audit_verdict.value not in {"SUPPORTED", "CONTRADICTED", "UNVERIFIABLE"}:
            verdict_cell += f" (`{ec.audit_verdict.value}`)"
        lines.append(
            f"| {ec.claim_number} | `{ec.claim_id}` | {verdict_cell} | "
            f"{_escape_md_cell(loc_cell, 220)} | {_escape_md_cell(ec.rationale, 480)} |"
        )

    dc = dossier.data_and_code_check
    lines.extend(["", "## 4. Data and Code Check", "", dc.summary, ""])
    lines.append("### Verified")
    if dc.verified:
        for item in dc.verified:
            loc = f" (`{item.location}`)" if item.location else ""
            lines.append(f"- **{item.item}**{loc}: {item.details}")
    else:
        lines.append("- None.")

    lines.extend(["", "### Failed"])
    if dc.failed:
        for item in dc.failed:
            loc = f" (`{item.location}`)" if item.location else ""
            lines.append(f"- **{item.item}**{loc}: {item.details}")
    else:
        lines.append("- None.")

    lines.extend(["", "### Could Not Be Run"])
    if dc.could_not_be_run:
        for item in dc.could_not_be_run:
            loc = f" (`{item.location}`)" if item.location else ""
            lines.append(f"- **{item.item}**{loc}: {item.details}")
    else:
        lines.append("- None.")

    lines.extend(["", "## 5. Reporting Gaps", "", "### Documented Problems"])
    if dossier.reporting_gaps.documented_problems:
        for prob in dossier.reporting_gaps.documented_problems:
            lines.append(f"- {prob}")
    else:
        lines.append("- None documented.")

    lines.extend(["", "### Missing Information"])
    if dossier.reporting_gaps.missing_information:
        for miss in dossier.reporting_gaps.missing_information:
            lines.append(f"- {miss}")
    else:
        lines.append("- None flagged.")

    lines.extend(["", "## 6. Questions for the Authors", ""])
    for idx, q in enumerate(dossier.questions_for_authors, start=1):
        lines.append(f"{idx}. {q}")

    rec = dossier.recommendation
    lines.extend(
        [
            "",
            "## 7. Recommendation",
            "",
            f"- **Decision:** **{rec.decision.value}**",
            f"- **Confidence:** **{rec.confidence_level.value}** ({rec.confidence_percent}%)",
            f"- **Justification:** {rec.justification}",
        ]
    )

    det_lines: list[str] = []
    if result.forensic_audit is not None:
        fa = result.forensic_audit
        sha = getattr(fa, "sha256", "") or ""
        sha_part = f" | PDF SHA-256: `{sha[:16]}…`" if sha else ""
        det_lines.append(
            f"- **Forensics & Security:** {'CLEAN' if fa.clean else f'{len(fa.alerts)} alert(s)'}{sha_part}"
        )
    if result.statistical_audit is not None:
        sa = result.statistical_audit
        checked_n = getattr(sa, "stats_checked", getattr(sa, "checked_count", 0))
        if checked_n == 0 and sa.clean:
            sa_status = "N/A / UNCHECKED (0 APA statistical tests detected)"
        else:
            sa_status = f"{'CLEAN' if sa.clean else f'{len(sa.alerts)} alert(s)'} ({checked_n} test(s) checked)"
        det_lines.append(f"- **Statistical Audit (StatCheck/GRIM):** {sa_status}")
    if result.table_text_audit is not None:
        tta = result.table_text_audit
        comp_n = getattr(tta, "checked_claims", getattr(tta, "comparisons_made", getattr(tta, "checked_count", 0)))
        if comp_n == 0 and tta.clean:
            tta_status = "N/A / UNCHECKED (0 comparable table-text pairs)"
        else:
            tta_status = f"{'CLEAN' if tta.clean else f'{len(tta.alerts)} alert(s)'} ({comp_n} comparison(s))"
        det_lines.append(f"- **Table–Text Consistency:** {tta_status}")
    if result.effect_size_audit is not None:
        esa = result.effect_size_audit
        esa_results = getattr(esa, "results", []) or []
        computed_n = getattr(esa, "computed_count", len(esa_results))
        trivial_n = getattr(
            esa,
            "trivial_significant_count",
            sum(1 for r in esa_results if getattr(r, "significant_but_trivial", False)),
        )
        if computed_n == 0:
            esa_status = "N/A / UNCHECKED (0 computable effect sizes)"
        else:
            esa_status = f"{computed_n} computed, {trivial_n} statistically significant but trivial"
        det_lines.append(f"- **Effect Size Audit:** {esa_status}")
    if result.retraction_audit is not None:
        ra = result.retraction_audit
        dois_n = getattr(ra, "checked_dois", getattr(ra, "dois_checked", getattr(ra, "checked_count", 0)))
        ret_n = getattr(ra, "retracted_count", 0)
        if dois_n == 0 and ret_n == 0:
            ra_status = "N/A / UNCHECKED (0 DOIs detected)"
        else:
            ra_status = f"{dois_n} DOI(s) checked, {ret_n} retracted"
        det_lines.append(f"- **Retraction Check (OpenAlex/Crossref):** {ra_status}")
    if result.figure_audit is not None:
        fga = result.figure_audit
        if not fga.checked or fga.figures_inspected == 0:
            fga_status = (
                f"N/A / UNCHECKED (0 unique figures inspected"
                + (f"; {fga.figures_skipped_duplicates_or_icons} duplicate/icon skipped)" if fga.figures_skipped_duplicates_or_icons else ")")
            )
        else:
            fga_status = (
                f"{'CLEAN' if fga.clean else f'{len(fga.findings)} alert(s)'} "
                f"({fga.figures_inspected} unique figure(s) inspected"
                + (f", {fga.figures_skipped_duplicates_or_icons} duplicate/icon skipped)" if fga.figures_skipped_duplicates_or_icons else ")")
            )
        det_lines.append(f"- **Visual Figure Audit (Multimodal):** {fga_status}")
    if result.reanalysis_audit is not None:
        rea = result.reanalysis_audit
        if rea.indexed_files or rea.executions or rea.code_findings:
            det_lines.append(f"- **Code & Data Re-Analysis:** {rea.summary}")
    if result.grounding_audit is not None:
        ga = result.grounding_audit
        if ga.checked_references == 0:
            ga_status = "N/A / UNCHECKED (0 references checked)"
        else:
            ga_status = (
                f"{'CLEAN' if ga.clean else f'{ga.unverified_count} unverified'} "
                f"({ga.verified_count} verified, {ga.autocorrected_count} autocorrected / {ga.checked_references} checked)"
            )
        det_lines.append(f"- **Grounding Anti-Hallucination:** {ga_status}")
    if result.usage is not None:
        u = result.usage
        cost_str = f" · Est. cost: ${u.estimated_cost_usd:.5f}" if u.estimated_cost_usd is not None else ""
        time_str = f" · Elapsed: {u.elapsed_seconds:.2f}s" if u.elapsed_seconds is not None else ""
        models_str = f" · Models: {', '.join(u.models_used)}" if u.models_used else ""
        det_lines.append(
            f"- **Runtime & Cost Telemetry:** {u.llm_calls} LLM call(s) · "
            f"{u.total_tokens:,} tokens ({u.prompt_tokens:,} in / {u.completion_tokens:,} out)"
            f"{cost_str}{time_str}{models_str}"
        )
    if det_lines:
        lines.extend(["", "## Deterministic Integrity & Forensics Summary", "", *det_lines])

    ec_by_claim = {ec.claim_id: ec for ec in dossier.evidence_check}
    if result.claims:
        lines.extend(["", "## Appendix: Citation Drift & Verbatim Evidence"])
        for claim in result.claims:
            verdict = verdict_by_claim.get(claim.claim_id)
            ec_item = ec_by_claim.get(claim.claim_id)
            root_cit_quote = (
                ec_item.citations[0].quote
                if (ec_item and ec_item.citations and ec_item.citations[0].quote)
                else None
            )
            display_quote = (
                root_cit_quote
                if (root_cit_quote and root_cit_quote.startswith("[UNVERIFIED QUOTE]"))
                else claim.source_span.quote
            )
            page_str = f" · p. {claim.source_span.bbox.page}" if claim.source_span.bbox else ""
            lines.extend(
                [
                    "",
                    f"### `{claim.claim_id}` — {claim.text}",
                    f"- **Location:** `{paper_id}` · {claim.source_span.section or 'Body'}{page_str}",
                    f"- **Manuscript Quote:** > \"{display_quote}\"",
                ]
            )
            if verdict is not None:
                rubric_lbl = ec_item.verdict.value if ec_item else verdict.verdict.value
                lines.append(
                    f"- **Rubric Verdict:** **{rubric_lbl}** | **Audit Verdict:** `{verdict.verdict.value}` | **Drift:** `{verdict.drift_severity.value}`"
                )
            if verdict and verdict.source_quote:
                ev_loc_bits = [f"`{verdict.primary_paper_id or paper_id}`"]
                if verdict.primary_section:
                    ev_loc_bits.append(f"sec. {verdict.primary_section}")
                if verdict.primary_page is not None:
                    ev_loc_bits.append(f"p. {verdict.primary_page}")
                lines.append(
                    f"- **Primary Evidence ({' · '.join(ev_loc_bits)}):** > \"{verdict.source_quote}\""
                )
            if verdict and verdict.drift_timeline:
                lines.append("- **Citation Chain / Drift Timeline:**")
                for step in verdict.drift_timeline:
                    note_part = f" *(Note: {step.distortion_note})*" if step.distortion_note else ""
                    lines.append(
                        f"  - **Hop {step.hop}** (`{step.paper_id}` — {step.paper_title}): "
                        f"\"{step.statement_in_paper}\"{note_part}"
                    )

    orphan_verdicts = [v for v in result.verdicts if v.claim_id not in claim_by_id]
    if orphan_verdicts:
        lines.extend(["", "## Additional Verdicts"])
        for v in orphan_verdicts:
            lines.append(f"- `{v.claim_id}`: **{v.verdict.value}** — {v.summary}")

    return "\n".join(lines).strip() + "\n"


def build_json_report(result: ReviewResult) -> dict[str, Any]:
    """Build a complete structured JSON export of the scientific audit including the 7-section Dossier."""
    if result.dossier is None:
        result = result.model_copy(update={"dossier": build_review_dossier(result)})
    verdict_counts = Counter(v.verdict.value for v in result.verdicts)
    rubric_verdict_counts = (
        Counter(ec.verdict.value for ec in result.dossier.evidence_check)
        if result.dossier
        else Counter()
    )
    payload = result.model_dump(mode="json")
    payload["summary"] = {
        "total_claims": len(result.claims),
        "total_verdicts": len(result.verdicts),
        "rubric_verdict_counts": dict(rubric_verdict_counts),
        "verdict_counts": dict(verdict_counts),
        "total_graph_nodes": len(result.graph.nodes),
        "total_graph_edges": len(result.graph.edges),
        "overall_fidelity_score": result.overall_fidelity_score,
        "recommendation": result.dossier.recommendation.decision.value if result.dossier else None,
        "usage": result.usage.model_dump(mode="json") if result.usage else None,
    }
    return payload
