"""Deterministic Effect Size Calculator (Cohen's d, Hedges' g, Odds Ratio, Risk Ratio, r).

Computes effect sizes purely in Python (stdlib `math`) whenever complete parameters
are reported in prose or tables — never fabricates missing inputs — and flags
`significant_but_trivial=True` when p < 0.05 accompanies a trivial effect size.
"""

from __future__ import annotations

import logging
import math
import re
import time
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from app.stats_check import normalize_locale_decimals

logger = logging.getLogger(__name__)


class EffectSizeResult(BaseModel):
    """Single deterministically computed effect size with magnitude & clinical/practical check."""

    claim_or_location: str
    effect_type: Literal["cohens_d", "hedges_g", "odds_ratio", "risk_ratio", "eta_squared", "other"]
    value: Optional[float] = None
    interpretation: Literal["trivial", "small", "medium", "large", "very_large", "unknown"]
    significant_but_trivial: bool = False
    detail: str
    severity: Literal["low", "medium", "high"] = "low"


class EffectSizeAudit(BaseModel):
    """Aggregated deterministic effect-size audit."""

    results: list[EffectSizeResult] = Field(default_factory=list)
    clean: bool = True
    summary: str = ""


_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚÑ0-9])")

_GROUP_PM_RE = re.compile(
    r"([+-]?\d+(?:\.\d+)?)\s*(?:±|\+/-|\+-)\s*(\d+(?:\.\d+)?)\s*(?:\(\s*[nN]\s*=\s*(\d+)\s*\))?",
    re.IGNORECASE,
)

_GROUP_NAMED_RE = re.compile(
    r"(?:\bmean|\bM)\s*=\s*([+-]?\d+(?:\.\d+)?)\s*[,;(]\s*(?:SD|s\.d\.|DE)\s*=\s*(\d+(?:\.\d+)?)\s*[,;]\s*[nN]\s*=\s*(\d+)",
    re.IGNORECASE,
)

_TWO_RATIO_RE = re.compile(
    r"\b(\d+)\s*/\s*(\d+)\b[^.;]{0,70}?\b(?:vs\.?|versus|compared\s+(?:to|with)|frente\s+a|contra)\b[^.;]{0,70}?\b(\d+)\s*/\s*(\d+)\b",
    re.IGNORECASE,
)

_CORR_R_RE = re.compile(
    r"\br\s*(?:\(\s*(\d+)\s*\))?\s*=\s*([+-]?0?\.\d+|1(?:\.0+)?)",
    re.IGNORECASE,
)
_N_IN_CLAUSE_RE = re.compile(r"\b[nN]\s*=\s*(\d+(?:,\d{3})*)\b")

_SIG_P_RE = re.compile(
    r"\b[pP]\s*(?:[<≤]=?|=)\s*(0?\.(?:0[0-4]\d*|00\d*))\b|\bstatistically\s+significant\b|\bestad[ií]sticamente\s+significativ[oa]\b",
    re.IGNORECASE,
)


def compute_cohens_d_and_hedges_g(
    mean1: float,
    sd1: float,
    n1: int,
    mean2: float,
    sd2: float,
    n2: int,
) -> tuple[Optional[float], Optional[float]]:
    """Compute Cohen's d and small-sample-corrected Hedges' g from two independent groups."""
    if n1 < 2 or n2 < 2 or sd1 < 0 or sd2 < 0:
        return None, None
    denom_df = n1 + n2 - 2
    if denom_df <= 0:
        return None, None
    pooled_var = (((n1 - 1) * (sd1 ** 2)) + ((n2 - 1) * (sd2 ** 2))) / denom_df
    if pooled_var <= 0:
        return None, None
    pooled_sd = math.sqrt(pooled_var)
    d = abs(mean1 - mean2) / pooled_sd
    correction = 1.0 - (3.0 / (4.0 * (n1 + n2) - 9.0)) if (4 * (n1 + n2) - 9) > 0 else 1.0
    g = d * correction
    return round(d, 4), round(g, 4)


def compute_odds_and_risk_ratio(
    events1: int,
    total1: int,
    events2: int,
    total2: int,
) -> tuple[Optional[float], Optional[float]]:
    """Compute Odds Ratio (OR) and Risk Ratio (RR) for a valid 2x2 table."""
    if total1 <= 0 or total2 <= 0 or events1 < 0 or events2 < 0:
        return None, None
    if events1 > total1 or events2 > total2:
        return None, None
    p1 = events1 / total1
    p2 = events2 / total2
    rr = round(p1 / p2, 4) if p2 > 0 else None

    non1 = total1 - events1
    non2 = total2 - events2
    if events2 > 0 and non1 > 0 and non2 > 0:
        or_val = round((events1 * non2) / (non1 * events2), 4)
    else:
        or_val = None
    return or_val, rr


def interpret_d(value: float) -> Literal["trivial", "small", "medium", "large", "very_large"]:
    v = abs(value)
    if v < 0.2:
        return "trivial"
    if v < 0.5:
        return "small"
    if v < 0.8:
        return "medium"
    if v < 1.2:
        return "large"
    return "very_large"


def interpret_ratio(value: float) -> Literal["trivial", "small", "medium", "large", "very_large", "unknown"]:
    if value <= 0 or not math.isfinite(value):
        return "unknown"
    sym = max(value, 1.0 / value)
    if sym < 1.2:
        return "trivial"
    if sym < 1.5:
        return "small"
    if sym < 2.5:
        return "medium"
    if sym < 4.0:
        return "large"
    return "very_large"


def interpret_r(value: float) -> Literal["trivial", "small", "medium", "large", "very_large"]:
    v = abs(value)
    if v < 0.10:
        return "trivial"
    if v < 0.30:
        return "small"
    if v < 0.50:
        return "medium"
    if v < 0.70:
        return "large"
    return "very_large"


def _build_effect_size_summary(audit: EffectSizeAudit, *, language: str = "es") -> str:
    is_en = (language or "es").strip().lower().startswith("en")
    if not audit.results:
        return (
            "Deterministic effect size check: insufficient complete parameters (mean/SD/n, 2x2 counts, or r/N)."
            if is_en
            else "Cálculo de tamaños de efecto: sin parámetros completos suficientes (media/SD/N, 2×2 o r/N)."
        )
    trivial_sig = [r for r in audit.results if r.significant_but_trivial]
    lines = [
        (
            f"Deterministically computed effect sizes: {len(audit.results)} "
            f"| Statistically significant but trivial: {len(trivial_sig)}."
            if is_en
            else f"Tamaños de efecto calculados deterministamente: {len(audit.results)} "
            f"| Significativos pero triviales: {len(trivial_sig)}."
        )
    ]
    for r in audit.results[:8]:
        flag = (
            " [SIGNIFICANT BUT TRIVIAL]"
            if (r.significant_but_trivial and is_en)
            else " [SIGNIFICATIVO PERO TRIVIAL]"
            if r.significant_but_trivial
            else ""
        )
        lines.append(
            f"- [{r.claim_or_location}] {r.effect_type}={r.value} ({r.interpretation}){flag}: {r.detail[:130]}"
        )
    return "\n".join(lines)[:1100]


def build_llm_effect_size_context(
    audit: Optional[EffectSizeAudit],
    *,
    language: str = "en",
) -> Optional[str]:
    """Return ONLY summary + medium/high effect-size findings (such as significant_but_trivial)."""
    if audit is None or not audit.results:
        return None
    is_en = (language or "en").strip().lower().startswith("en")
    actionable = [r for r in audit.results if r.severity in ("medium", "high") or r.significant_but_trivial]
    if not actionable:
        return None
    lines = [
        (
            "=== DETERMINISTIC EFFECT SIZES (PRACTICAL MAGNITUDE) ==="
            if is_en
            else "=== TAMAÑOS DE EFECTO DETERMINISTAS (MAGNITUD PRÁCTICA) ==="
        ),
        audit.summary,
        (
            "MANDATORY INSTRUCTION: Flag statistically significant results with trivial effect size "
            "(`significant_but_trivial`) in `reporting_gaps.documented_problems` and weigh practical impact."
            if is_en
            else "INSTRUCCIÓN OBLIGATORIA: Señala los resultados estadísticamente significativos pero con "
            "tamaño de efecto trivial (`significant_but_trivial`) en `reporting_gaps.documented_problems` "
            "y pondera su relevancia práctica en la `recommendation`."
        ),
    ]
    return "\n".join(lines)


def _scan_table_effect_sizes(
    tables: list[Any],
    *,
    is_en: bool,
    add_result: Any,
) -> None:
    """Compute effect sizes from extracted Markdown tables (e.g., two rows/cols with mean ± SD and n)."""
    for idx, tbl in enumerate(tables[:12], start=1):
        md = getattr(tbl, "markdown", None) if not isinstance(tbl, dict) else tbl.get("markdown")
        page = getattr(tbl, "page", None) if not isinstance(tbl, dict) else tbl.get("page")
        if not md:
            continue
        tbl_loc = f"Table {idx} (p. {page})" if page else f"Table {idx}"
        norm_md = normalize_locale_decimals(str(md))
        lines = [ln.strip() for ln in norm_md.splitlines() if ln.strip().startswith("|")]
        if len(lines) < 3:
            continue
        headers = [c.strip() for c in lines[0].strip("|").split("|")]
        n_col_idx = next(
            (i for i, h in enumerate(headers) if h.strip().lower() in {"n", "sample", "sample size", "count"}),
            None,
        )
        row_stats: list[tuple[str, float, float, int]] = []
        table_has_sig = bool(_SIG_P_RE.search(norm_md))
        for ln in lines[2:]:
            cells = [c.strip() for c in ln.strip("|").split("|")]
            if len(cells) < 2:
                continue
            row_lbl = cells[0] or "row"
            row_n: Optional[int] = None
            if n_col_idx is not None and n_col_idx < len(cells):
                nm = re.search(r"\b(\d+)\b", cells[n_col_idx])
                if nm:
                    row_n = int(nm.group(1))
            if row_n is None:
                nm = re.search(r"\b[nN]\s*=\s*(\d+)\b", ln)
                if nm:
                    row_n = int(nm.group(1))
            for cell in cells[1:]:
                pm = _GROUP_PM_RE.search(cell)
                if pm:
                    m_val = float(pm.group(1))
                    sd_val = float(pm.group(2))
                    n_val = int(pm.group(3)) if pm.group(3) else row_n
                    if n_val is not None and n_val >= 2:
                        row_stats.append((row_lbl, m_val, sd_val, n_val))
                        break
        if len(row_stats) >= 2:
            r1_lbl, m1, s1, n1 = row_stats[0]
            r2_lbl, m2, s2, n2 = row_stats[1]
            d_val, g_val = compute_cohens_d_and_hedges_g(m1, s1, n1, m2, s2, n2)
            if d_val is not None and g_val is not None:
                interp = interpret_d(g_val)
                sig_triv = table_has_sig and interp == "trivial"
                sev: Literal["low", "medium", "high"] = "high" if sig_triv else "low"
                add_result(
                    EffectSizeResult(
                        claim_or_location=tbl_loc,
                        effect_type="cohens_d",
                        value=d_val,
                        interpretation=interp,
                        significant_but_trivial=sig_triv,
                        severity=sev,
                        detail=(
                            f"{tbl_loc} ({r1_lbl} {m1}±{s1} n={n1} vs {r2_lbl} {m2}±{s2} n={n2}): "
                            f"Cohen's d={d_val}, Hedges' g={g_val} ({interp})."
                            + (
                                " Statistically significant but trivial effect."
                                if (sig_triv and is_en)
                                else " Estadísticamente significativo pero efecto trivial."
                                if sig_triv
                                else ""
                            )
                        ),
                    )
                )


def run_effect_size_audit(
    sections: dict[str, str],
    tables: Optional[list[Any]] = None,
    full_text: str = "",
    *,
    language: str = "es",
    timeout_seconds: float = 8.0,
) -> EffectSizeAudit:
    """Deterministically compute Cohen's d, Hedges' g, OR/RR, and correlation magnitude."""
    is_en = (language or "es").strip().lower().startswith("en")
    try:
        deadline = time.monotonic() + timeout_seconds
        results: list[EffectSizeResult] = []
        seen_keys: set[tuple[str, str, Optional[float]]] = set()

        def _add_result(item: EffectSizeResult) -> None:
            k = (item.claim_or_location, item.effect_type, item.value)
            if k not in seen_keys and len(results) < 25:
                seen_keys.add(k)
                results.append(item)

        sources: list[tuple[str, str]] = []
        for sec in ("Abstract", "Results", "Discussion", "Conclusion"):
            txt = (sections or {}).get(sec) or ""
            if txt.strip():
                sources.append((sec, txt[:30_000]))
        if not sources and full_text.strip():
            sources.append(("Body", full_text[:40_000]))

        for sec_name, block_text in sources:
            if time.monotonic() > deadline:
                break
            for sent in _SENTENCE_SPLIT_RE.split(normalize_locale_decimals(block_text)):
                if time.monotonic() > deadline or len(results) >= 25:
                    break
                cleaned = " ".join(sent.split()).strip()
                if len(cleaned) < 12:
                    continue

                is_sig = bool(_SIG_P_RE.search(cleaned))

                named_groups = _GROUP_NAMED_RE.findall(cleaned)
                if len(named_groups) >= 2:
                    m1, s1, n1 = float(named_groups[0][0]), float(named_groups[0][1]), int(named_groups[0][2])
                    m2, s2, n2 = float(named_groups[1][0]), float(named_groups[1][1]), int(named_groups[1][2])
                    d_val, g_val = compute_cohens_d_and_hedges_g(m1, s1, n1, m2, s2, n2)
                    if d_val is not None and g_val is not None:
                        interp = interpret_d(g_val)
                        sig_triv = is_sig and interp == "trivial"
                        sev: Literal["low", "medium", "high"] = "high" if sig_triv else "low"
                        _add_result(
                            EffectSizeResult(
                                claim_or_location=sec_name,
                                effect_type="cohens_d",
                                value=d_val,
                                interpretation=interp,
                                significant_but_trivial=sig_triv,
                                severity=sev,
                                detail=(
                                    (
                                        f"Two-group comparison (M1={m1}, SD1={s1}, n1={n1} vs. "
                                        f"M2={m2}, SD2={s2}, n2={n2}): Cohen's d={d_val}, Hedges' g={g_val} ({interp})."
                                        + (" Statistically significant but trivial effect." if sig_triv else "")
                                    )
                                    if is_en
                                    else (
                                        f"Comparación de dos grupos (M1={m1}, SD1={s1}, n1={n1} vs. "
                                        f"M2={m2}, SD2={s2}, n2={n2}): Cohen's d={d_val}, Hedges' g={g_val} ({interp})."
                                        + (" Estadísticamente significativo pero efecto trivial." if sig_triv else "")
                                    )
                                ),
                            )
                        )
                        _add_result(
                            EffectSizeResult(
                                claim_or_location=sec_name,
                                effect_type="hedges_g",
                                value=g_val,
                                interpretation=interp,
                                significant_but_trivial=sig_triv,
                                severity=sev,
                                detail=(
                                    f"Sample-size-corrected Hedges' g (n={n1}+{n2}): g={g_val} ({interp})."
                                    if is_en
                                    else f"Hedges' g corregido por tamaño muestral (n={n1}+{n2}): g={g_val} ({interp})."
                                ),
                            )
                        )
                        continue

                pm_groups = [g for g in _GROUP_PM_RE.findall(cleaned) if g[2]]
                if len(pm_groups) >= 2:
                    m1, s1, n1 = float(pm_groups[0][0]), float(pm_groups[0][1]), int(pm_groups[0][2])
                    m2, s2, n2 = float(pm_groups[1][0]), float(pm_groups[1][1]), int(pm_groups[1][2])
                    d_val, g_val = compute_cohens_d_and_hedges_g(m1, s1, n1, m2, s2, n2)
                    if d_val is not None and g_val is not None:
                        interp = interpret_d(g_val)
                        sig_triv = is_sig and interp == "trivial"
                        sev = "high" if sig_triv else "low"
                        _add_result(
                            EffectSizeResult(
                                claim_or_location=sec_name,
                                effect_type="cohens_d",
                                value=d_val,
                                interpretation=interp,
                                significant_but_trivial=sig_triv,
                                severity=sev,
                                detail=(
                                    (
                                        f"Two groups ({m1}±{s1}, n={n1} vs. {m2}±{s2}, n={n2}): "
                                        f"Cohen's d={d_val}, Hedges' g={g_val} ({interp})."
                                        + (" Statistically significant but trivial effect." if sig_triv else "")
                                    )
                                    if is_en
                                    else (
                                        f"Dos grupos ({m1}±{s1}, n={n1} vs. {m2}±{s2}, n={n2}): "
                                        f"Cohen's d={d_val}, Hedges' g={g_val} ({interp})."
                                        + (" Estadísticamente significativo pero efecto trivial." if sig_triv else "")
                                    )
                                ),
                            )
                        )
                        _add_result(
                            EffectSizeResult(
                                claim_or_location=sec_name,
                                effect_type="hedges_g",
                                value=g_val,
                                interpretation=interp,
                                significant_but_trivial=sig_triv,
                                severity=sev,
                                detail=(
                                    f"Sample-size-corrected Hedges' g (n={n1}+{n2}): g={g_val} ({interp})."
                                    if is_en
                                    else f"Hedges' g corregido por muestra (n={n1}+{n2}): g={g_val} ({interp})."
                                ),
                            )
                        )
                        continue

                for r_m in _TWO_RATIO_RE.finditer(cleaned):
                    e1, t1, e2, t2 = int(r_m.group(1)), int(r_m.group(2)), int(r_m.group(3)), int(r_m.group(4))
                    or_val, rr_val = compute_odds_and_risk_ratio(e1, t1, e2, t2)
                    if rr_val is not None:
                        interp_rr = interpret_ratio(rr_val)
                        sig_triv = is_sig and interp_rr == "trivial"
                        sev = "high" if sig_triv else "low"
                        _add_result(
                            EffectSizeResult(
                                claim_or_location=sec_name,
                                effect_type="risk_ratio",
                                value=rr_val,
                                interpretation=interp_rr,
                                significant_but_trivial=sig_triv,
                                severity=sev,
                                detail=(
                                    (
                                        f"Proportions {e1}/{t1} vs. {e2}/{t2}: Risk Ratio (RR)={rr_val}"
                                        + (f", Odds Ratio (OR)={or_val}" if or_val is not None else "")
                                        + f" ({interp_rr})."
                                    )
                                    if is_en
                                    else (
                                        f"Proporciones {e1}/{t1} vs. {e2}/{t2}: Risk Ratio (RR)={rr_val}"
                                        + (f", Odds Ratio (OR)={or_val}" if or_val is not None else "")
                                        + f" ({interp_rr})."
                                    )
                                ),
                            )
                        )
                    if or_val is not None:
                        interp_or = interpret_ratio(or_val)
                        sig_triv = is_sig and interp_or == "trivial"
                        sev = "high" if sig_triv else "low"
                        _add_result(
                            EffectSizeResult(
                                claim_or_location=sec_name,
                                effect_type="odds_ratio",
                                value=or_val,
                                interpretation=interp_or,
                                significant_but_trivial=sig_triv,
                                severity=sev,
                                detail=(
                                    f"2×2 table ({e1}/{t1} vs. {e2}/{t2}): Odds Ratio (OR)={or_val} ({interp_or})."
                                    if is_en
                                    else f"Tabla 2×2 ({e1}/{t1} vs. {e2}/{t2}): Odds Ratio (OR)={or_val} ({interp_or})."
                                ),
                            )
                        )

                for c_m in _CORR_R_RE.finditer(cleaned):
                    df_str, r_str = c_m.group(1), c_m.group(2)
                    r_val = float(r_str)
                    if abs(r_val) > 1.0:
                        continue
                    n_match = _N_IN_CLAUSE_RE.search(cleaned)
                    n_val = (
                        int(n_match.group(1).replace(",", ""))
                        if n_match
                        else (int(df_str) + 2 if df_str else None)
                    )
                    if n_val is None or n_val < 3:
                        continue
                    interp_r = interpret_r(r_val)
                    sig_triv = is_sig and interp_r == "trivial"
                    sev = "high" if sig_triv else "low"
                    _add_result(
                        EffectSizeResult(
                            claim_or_location=sec_name,
                            effect_type="other",
                            value=round(r_val, 4),
                            interpretation=interp_r,
                            significant_but_trivial=sig_triv,
                            severity=sev,
                            detail=(
                                (
                                    f"Correlation r={r_val} (N={n_val}, r²={r_val ** 2:.4f}): {interp_r} magnitude."
                                    + (" Statistically significant but trivial effect." if sig_triv else "")
                                )
                                if is_en
                                else (
                                    f"Correlación r={r_val} (N={n_val}, r²={r_val ** 2:.4f}): magnitud {interp_r}."
                                    + (" Estadísticamente significativa pero efecto trivial." if sig_triv else "")
                                )
                            ),
                        )
                    )

        if tables:
            _scan_table_effect_sizes(tables, is_en=is_en, add_result=_add_result)

        clean = not any(r.significant_but_trivial or r.severity in ("medium", "high") for r in results)
        audit = EffectSizeAudit(results=results, clean=clean)
        audit.summary = _build_effect_size_summary(audit, language=language)
        return audit

    except Exception as exc:
        logger.warning("Unhandled exception in run_effect_size_audit: %s", exc)
        return EffectSizeAudit(
            results=[],
            clean=True,
            summary=(
                f"Effect size calculation skipped due to error: {exc}"[:280]
                if is_en
                else f"Cálculo de tamaños de efecto omitido por error: {exc}"[:280]
            ),
        )
