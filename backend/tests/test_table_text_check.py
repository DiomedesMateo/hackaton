"""Unit tests for deterministic Table-Text Consistency verification."""

from __future__ import annotations

from app.table_text_check import TableTextAudit, run_table_text_audit


def test_detects_clear_percentage_mismatch_between_text_and_table() -> None:
    sections = {
        "Abstract": "Biomarker Alpha achieved a sensitivity of 92.5% in the validation cohort.",
        "Results": "In Table 1, Biomarker Alpha sensitivity reached 92.5%.",
    }
    tables = [
        {
            "page": 4,
            "markdown": (
                "| Model | Sensitivity (%) | Specificity (%) |\n"
                "| --- | --- | --- |\n"
                "| Biomarker Alpha | 78.0% | 89.2% |\n"
                "| Baseline Model | 65.0% | 72.1% |"
            ),
        }
    ]

    audit = run_table_text_audit(sections, tables)
    assert isinstance(audit, TableTextAudit)
    assert audit.checked_claims >= 1
    assert audit.clean is False
    assert any(
        a.type == "percentage_mismatch"
        and a.severity == "high"
        and a.reported_in_text == "92.5%"
        and a.found_in_table == "78.0%"
        for a in audit.alerts
    )


def test_consistent_text_and_table_is_clean() -> None:
    sections = {
        "Results": "Biomarker Alpha achieved a sensitivity of 78.0% in the validation cohort.",
    }
    tables = [
        {
            "page": 4,
            "markdown": (
                "| Model | Sensitivity (%) |\n"
                "| --- | --- |\n"
                "| Biomarker Alpha | 78.0% |"
            ),
        }
    ]

    audit = run_table_text_audit(sections, tables)
    assert audit.clean is True
    assert audit.alerts == []


def test_fail_safe_when_no_tables_present() -> None:
    audit = run_table_text_audit({"Abstract": "Accuracy was 95%."}, [])
    assert audit.clean is True
    assert audit.checked_claims == 0
    assert audit.alerts == []
