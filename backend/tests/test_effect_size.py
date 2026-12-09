"""Unit tests for deterministic Effect Size Calculation (Cohen's d, Hedges' g, OR/RR, r)."""

from __future__ import annotations

from app.effect_size import (
    EffectSizeAudit,
    compute_cohens_d_and_hedges_g,
    run_effect_size_audit,
)


def test_cohens_d_and_hedges_g_exact_calculation() -> None:
    d, g = compute_cohens_d_and_hedges_g(12.0, 2.0, 30, 10.0, 2.0, 30)
    assert d == 1.0
    assert g is not None and 0.98 < g < 1.0

    sections = {
        "Results": (
            "Treatment group scored mean = 12.0, SD = 2.0, n = 30 compared to control "
            "mean = 10.0, SD = 2.0, n = 30 (p = 0.001)."
        )
    }
    audit = run_effect_size_audit(sections)
    assert isinstance(audit, EffectSizeAudit)
    d_res = [r for r in audit.results if r.effect_type == "cohens_d"]
    g_res = [r for r in audit.results if r.effect_type == "hedges_g"]
    assert len(d_res) == 1 and d_res[0].value == 1.0 and d_res[0].interpretation == "large"
    assert len(g_res) == 1 and g_res[0].interpretation == "large"
    assert d_res[0].significant_but_trivial is False


def test_flags_statistically_significant_but_trivial_effect() -> None:
    sections = {
        "Results": (
            "Group A achieved 10.1 ± 2.0 (n=5000) versus Group B at 10.0 ± 2.0 (n=5000), "
            "which was statistically significant (p < 0.001)."
        )
    }
    audit = run_effect_size_audit(sections)
    assert audit.clean is False
    assert any(
        r.effect_type == "cohens_d"
        and r.interpretation == "trivial"
        and r.significant_but_trivial is True
        and r.severity == "high"
        for r in audit.results
    )


def test_fail_safe_when_parameters_missing() -> None:
    audit = run_effect_size_audit({"Abstract": "The intervention improved outcomes slightly."})
    assert audit.clean is True
    assert audit.results == []
