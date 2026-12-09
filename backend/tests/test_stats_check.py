"""Unit tests for deterministic statistical verification (StatCheck & strict GRIM)."""

from __future__ import annotations

from app.stats_check import StatisticalAudit, run_statistical_audit


def test_valid_z_statistic_with_rounding() -> None:
    audit = run_statistical_audit({1: "The treatment effect was significant (z = 2.44, P = 0.014)."})

    assert isinstance(audit, StatisticalAudit)
    assert audit.checked_count == 1
    assert audit.clean is True
    assert not any(a.severity in ("medium", "high") for a in audit.alerts)


def test_decision_error_crossing_005_flagged_high() -> None:
    audit = run_statistical_audit({2: "We observed a significant effect (z = 0.85, p = 0.012)."})

    assert audit.clean is False
    assert audit.checked_count == 1
    assert any(
        a.type == "pvalue_mismatch" and a.severity == "high" and a.location == "Page 2"
        for a in audit.alerts
    )


def test_grim_violation_and_impossible_ratio() -> None:
    audit = run_statistical_audit(
        {
            3: "Response rate was 53.2% (n=10) in subgroup A, and 12/10 (120.0%) completed follow-up."
        }
    )

    assert audit.clean is False
    types = {a.type for a in audit.alerts}
    assert "grim_violation" in types
    assert "ratio_mismatch" in types
    assert all(a.severity == "high" for a in audit.alerts if a.type in {"grim_violation", "ratio_mismatch"})


def test_relative_percentage_increase_not_flagged() -> None:
    audit = run_statistical_audit(
        {1: "Expression levels showed a 250% increase compared to baseline control."}
    )

    assert audit.clean is True
    assert audit.alerts == []


def test_empty_input_is_safe() -> None:
    audit = run_statistical_audit({})
    assert audit.clean is True
    assert audit.checked_count == 0
    assert audit.alerts == []
