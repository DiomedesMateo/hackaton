"""Deterministic statistical verification (StatCheck-style p-value recomputation & strict GRIM).

Eliminates LLM arithmetic hallucinations without heavy mandatory dependencies:
- Always verifies z-statistics via stdlib math.erfc.
- Conditionally verifies t(df), F(df1, df2), and chi2(df) when scipy.stats is available.
- Checks explicit X% (k/N) ratios, strict GRIM for integer N in [2, 99], and impossible proportions.
- Strict fail-safe: never raises unhandled exceptions.
"""

from __future__ import annotations

import logging
import math
import re
import time
from typing import Literal, Optional

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

try:
    from scipy import stats as _scipy_stats  # type: ignore[import-untyped]
except Exception:
    _scipy_stats = None


class StatisticalAlert(BaseModel):
    """Single deterministic statistical inconsistency finding."""

    type: Literal[
        "pvalue_mismatch",
        "grim_violation",
        "impossible_percentage",
        "ratio_mismatch",
        "processing_error",
    ]
    severity: Literal["low", "medium", "high"]
    detail: str
    location: Optional[str] = None
    reported_value: Optional[str] = None
    computed_value: Optional[str] = None


class StatisticalAudit(BaseModel):
    """Aggregated deterministic statistical verification result."""

    alerts: list[StatisticalAlert] = Field(default_factory=list)
    checked_count: int = 0
    clean: bool = True
    summary: str = ""


_Z_STAT_RE = re.compile(
    r"\bz\s*=\s*([+-]?\d+(?:\.\d+)?)\s*[,;]\s*[pP]\s*([<>=≤≥]=?)\s*(0?\.\d+|1(?:\.0+)?)",
    re.IGNORECASE,
)
_T_STAT_RE = re.compile(
    r"\bt\s*\(\s*(\d+(?:\.\d+)?)\s*\)\s*=\s*([+-]?\d+(?:\.\d+)?)\s*[,;]\s*[pP]\s*([<>=≤≥]=?)\s*(0?\.\d+|1(?:\.0+)?)",
    re.IGNORECASE,
)
_F_STAT_RE = re.compile(
    r"\bF\s*\(\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*\)\s*=\s*(\d+(?:\.\d+)?)\s*[,;]\s*[pP]\s*([<>=≤≥]=?)\s*(0?\.\d+|1(?:\.0+)?)",
    re.IGNORECASE,
)
_CHI2_STAT_RE = re.compile(
    r"(?:\bchi2|\bχ2|χ²)\s*\(\s*(\d+(?:\.\d+)?)\s*\)\s*=\s*(\d+(?:\.\d+)?)\s*[,;]\s*[pP]\s*([<>=≤≥]=?)\s*(0?\.\d+|1(?:\.0+)?)",
    re.IGNORECASE,
)

_PCT_THEN_RATIO_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*%\s*\(\s*(\d+)\s*/\s*(\d+)\s*\)"
)
_RATIO_THEN_PCT_RE = re.compile(
    r"\b(\d+)\s*/\s*(\d+)\s*\(\s*(\d+(?:\.\d+)?)\s*%\s*\)"
)

_GRIM_PCT_N_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*%\s*\(\s*[nN]\s*=\s*(\d+)\s*\)"
)

_IMPOSSIBLE_PROP_RE = re.compile(
    r"((?:-\s*\d+(?:\.\d+)?|\d{3,}(?:\.\d+)?))\s*%\s+(?:of\s+(?:the\s+)?(?:patients?|participants?|subjects?|cases?|samples?|respondents?|individuals?|cohort|population|students?)|de\s+los\s+(?:pacientes|participantes|sujetos|casos|muestras))",
    re.IGNORECASE,
)

_RELATIVE_CHANGE_RE = re.compile(
    r"\b(?:increase[ds]?|increasing|decrease[ds]?|decreasing|reduc(?:e[ds]?|tion)|growth|grew|ris(?:e[ns]?|ing)|drop(?:ped|s)?|higher|lower|more|less|gain(?:ed|s)?|change[ds]?|aumento|incremento|reducci[oó]n|disminuci[oó]n|mayor|menor)\b",
    re.IGNORECASE,
)


_LOCALE_DECIMAL_RE = re.compile(
    r"(\bF\s*\(\s*\d+\s*,\s*\d+\s*\))"
    r"|(\[\s*\d+(?:\s*,\s*\d+)+\s*\])"
    r"|(?<![\d.,])([+-]?0),(\d+)(?!,\d)"
    r"|(?<![\d.,])([+-]?\d+),(\d{1,2})(?!\d|,\d)"
)


def normalize_locale_decimals(text: str) -> str:
    """Convert unambiguous European/Spanish decimal commas (e.g. `12,5%`, `p = 0,03`) to dots.

    Preserves English thousands (`1,250`), F-test degrees of freedom (`F(2,45)`),
    and bracket citation lists (`[1,2]`).
    """
    if not text or "," not in text:
        return text

    def _repl(match: re.Match[str]) -> str:
        if match.group(1) is not None:
            return match.group(1)
        if match.group(2) is not None:
            return match.group(2)
        if match.group(3) is not None:
            return f"{match.group(3)}.{match.group(4)}"
        return f"{match.group(5)}.{match.group(6)}"

    return _LOCALE_DECIMAL_RE.sub(_repl, text)


def _decimal_places(num_str: str) -> int:
    if "." not in num_str:
        return 0
    return len(num_str.split(".", 1)[1])


def _normalize_op(op: str) -> str:
    return op.replace("≤", "<=").replace("≥", ">=").strip()


def _z_two_tailed_p(z_val: float) -> float:
    return math.erfc(abs(z_val) / math.sqrt(2.0))


def _evaluate_p_range(
    *,
    stat_label: str,
    p_low: float,
    p_high: float,
    p_point: float,
    op: str,
    p_rep: float,
    p_rep_str: str,
    location: str,
    is_en: bool = False,
) -> Optional[StatisticalAlert]:
    """Compare reported p-value and operator against rounding-aware [p_low, p_high] interval."""
    p_tol = 0.5 * (10.0 ** (-_decimal_places(p_rep_str))) + 1e-6
    op_norm = _normalize_op(op)

    def _is_consistent(lo: float, hi: float) -> bool:
        if op_norm == "=":
            return (lo - p_tol) <= p_rep <= (hi + p_tol)
        if op_norm in {"<", "<="}:
            return lo <= (p_rep + p_tol)
        if op_norm in {">", ">="}:
            return hi >= (p_rep - p_tol)
        return True

    if _is_consistent(p_low, p_high):
        return None

    if _is_consistent(p_low / 2.0, p_high / 2.0):
        return StatisticalAlert(
            type="pvalue_mismatch",
            severity="low",
            detail=(
                f"{stat_label} reports p {op_norm} {p_rep_str}, matching a one-tailed test "
                f"(p_one_tailed ≈ {p_point / 2.0:.4f}) rather than two-tailed (p_two_tailed ≈ {p_point:.4f})."
                if is_en
                else f"{stat_label} reporta p {op_norm} {p_rep_str}, que coincide con una prueba de una cola "
                f"(p_one_tailed ≈ {p_point / 2.0:.4f}) pero no con dos colas (p_two_tailed ≈ {p_point:.4f})."
            ),
            location=location,
            reported_value=f"p {op_norm} {p_rep_str}",
            computed_value=f"p = {p_point:.4f} (2-tailed) / {p_point / 2.0:.4f} (1-tailed)",
        )

    rep_sig = (op_norm in {"<", "<="} and p_rep <= 0.05) or (op_norm == "=" and p_rep < 0.05)
    rep_nonsig = (op_norm in {">", ">="} and p_rep >= 0.05) or (op_norm == "=" and p_rep >= 0.05)

    calc_nonsig_even_1tail = (p_low / 2.0) >= 0.05
    calc_sig_2tail = p_high < 0.05

    if (rep_sig and calc_nonsig_even_1tail) or (rep_nonsig and calc_sig_2tail):
        return StatisticalAlert(
            type="pvalue_mismatch",
            severity="high",
            detail=(
                f"Statistical decision error in {stat_label}: reported p {op_norm} {p_rep_str}, "
                f"but recalculated p = {p_point:.4f} (crosses α = 0.05 threshold)."
                if is_en
                else f"Error de decisión estadística en {stat_label}: reportado p {op_norm} {p_rep_str}, "
                f"pero el valor recalculado es p = {p_point:.4f} (cruza el umbral α = 0.05)."
            ),
            location=location,
            reported_value=f"p {op_norm} {p_rep_str}",
            computed_value=f"p = {p_point:.4f}",
        )

    if op_norm == "=":
        dist = min(abs(p_rep - p_low), abs(p_rep - p_high))
        if dist > 0.01:
            return StatisticalAlert(
                type="pvalue_mismatch",
                severity="medium",
                detail=(
                    f"p-value discrepancy in {stat_label}: reported p = {p_rep_str}, "
                    f"recalculated p = {p_point:.4f} (difference > 0.01 beyond rounding margin)."
                    if is_en
                    else f"Discrepancia en {stat_label}: reportado p = {p_rep_str}, "
                    f"recalculado p = {p_point:.4f} (diferencia > 0.01 fuera del margen de redondeo)."
                ),
                location=location,
                reported_value=f"p = {p_rep_str}",
                computed_value=f"p = {p_point:.4f}",
            )

    if op_norm in {"<", "<=", ">", ">="}:
        return StatisticalAlert(
            type="pvalue_mismatch",
            severity="medium",
            detail=(
                f"Inconsistent inequality in {stat_label}: reported p {op_norm} {p_rep_str}, "
                f"recalculated p = {p_point:.4f}."
                if is_en
                else f"Desigualdad inconsistente en {stat_label}: reportado p {op_norm} {p_rep_str}, "
                f"recalculado p = {p_point:.4f}."
            ),
            location=location,
            reported_value=f"p {op_norm} {p_rep_str}",
            computed_value=f"p = {p_point:.4f}",
        )

    return None


def _check_statcheck_on_page(text: str, location: str, *, is_en: bool = False) -> tuple[int, list[StatisticalAlert]]:
    checked = 0
    alerts: list[StatisticalAlert] = []

    for m in _Z_STAT_RE.finditer(text):
        val_str, op, p_str = m.group(1), m.group(2), m.group(3)
        try:
            z_val = float(val_str)
            p_rep = float(p_str)
            if not (0.0 <= p_rep <= 1.0):
                continue
            checked += 1
            delta = 0.5 * (10.0 ** (-_decimal_places(val_str)))
            p_a = _z_two_tailed_p(max(0.0, abs(z_val) - delta))
            p_b = _z_two_tailed_p(abs(z_val) + delta)
            p_point = _z_two_tailed_p(z_val)
            alert = _evaluate_p_range(
                stat_label=f"z = {val_str}",
                p_low=min(p_a, p_b),
                p_high=max(p_a, p_b),
                p_point=p_point,
                op=op,
                p_rep=p_rep,
                p_rep_str=p_str,
                location=location,
                is_en=is_en,
            )
            if alert:
                alerts.append(alert)
        except Exception:
            continue

    if _scipy_stats is not None:
        for m in _T_STAT_RE.finditer(text):
            df_str, val_str, op, p_str = m.group(1), m.group(2), m.group(3), m.group(4)
            try:
                df = float(df_str)
                t_val = float(val_str)
                p_rep = float(p_str)
                if df <= 0 or not (0.0 <= p_rep <= 1.0):
                    continue
                checked += 1
                delta = 0.5 * (10.0 ** (-_decimal_places(val_str)))
                p_a = float(2.0 * _scipy_stats.t.sf(max(0.0, abs(t_val) - delta), df))
                p_b = float(2.0 * _scipy_stats.t.sf(abs(t_val) + delta, df))
                p_point = float(2.0 * _scipy_stats.t.sf(abs(t_val), df))
                alert = _evaluate_p_range(
                    stat_label=f"t({df_str}) = {val_str}",
                    p_low=min(p_a, p_b),
                    p_high=max(p_a, p_b),
                    p_point=p_point,
                    op=op,
                    p_rep=p_rep,
                    p_rep_str=p_str,
                    location=location,
                    is_en=is_en,
                )
                if alert:
                    alerts.append(alert)
            except Exception:
                continue

        for m in _F_STAT_RE.finditer(text):
            df1_s, df2_s, val_str, op, p_str = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
            try:
                df1, df2 = float(df1_s), float(df2_s)
                f_val = float(val_str)
                p_rep = float(p_str)
                if df1 <= 0 or df2 <= 0 or f_val < 0 or not (0.0 <= p_rep <= 1.0):
                    continue
                checked += 1
                delta = 0.5 * (10.0 ** (-_decimal_places(val_str)))
                p_a = float(_scipy_stats.f.sf(max(0.0, f_val - delta), df1, df2))
                p_b = float(_scipy_stats.f.sf(f_val + delta, df1, df2))
                p_point = float(_scipy_stats.f.sf(f_val, df1, df2))
                alert = _evaluate_p_range(
                    stat_label=f"F({df1_s}, {df2_s}) = {val_str}",
                    p_low=min(p_a, p_b),
                    p_high=max(p_a, p_b),
                    p_point=p_point,
                    op=op,
                    p_rep=p_rep,
                    p_rep_str=p_str,
                    location=location,
                    is_en=is_en,
                )
                if alert:
                    alerts.append(alert)
            except Exception:
                continue

        for m in _CHI2_STAT_RE.finditer(text):
            df_str, val_str, op, p_str = m.group(1), m.group(2), m.group(3), m.group(4)
            try:
                df = float(df_str)
                c_val = float(val_str)
                p_rep = float(p_str)
                if df <= 0 or c_val < 0 or not (0.0 <= p_rep <= 1.0):
                    continue
                checked += 1
                delta = 0.5 * (10.0 ** (-_decimal_places(val_str)))
                p_a = float(_scipy_stats.chi2.sf(max(0.0, c_val - delta), df))
                p_b = float(_scipy_stats.chi2.sf(c_val + delta, df))
                p_point = float(_scipy_stats.chi2.sf(c_val, df))
                alert = _evaluate_p_range(
                    stat_label=f"chi2({df_str}) = {val_str}",
                    p_low=min(p_a, p_b),
                    p_high=max(p_a, p_b),
                    p_point=p_point,
                    op=op,
                    p_rep=p_rep,
                    p_rep_str=p_str,
                    location=location,
                    is_en=is_en,
                )
                if alert:
                    alerts.append(alert)
            except Exception:
                continue

    return checked, alerts


def _check_ratios_and_grim_on_page(text: str, location: str, *, is_en: bool = False) -> tuple[int, list[StatisticalAlert]]:
    checked = 0
    alerts: list[StatisticalAlert] = []

    def _verify_ratio(pct_str: str, k_str: str, n_str: str) -> None:
        nonlocal checked
        k = int(k_str)
        n = int(n_str)
        if n <= 0:
            return
        pct_rep = float(pct_str)
        checked += 1

        if k > n:
            alerts.append(
                StatisticalAlert(
                    type="ratio_mismatch",
                    severity="high",
                    detail=(
                        f"Impossible fraction {k}/{n} ({pct_str}%): numerator ({k}) exceeds denominator ({n})."
                        if is_en
                        else f"Fracción imposible {k}/{n} ({pct_str}%): el numerador ({k}) supera al denominador ({n})."
                    ),
                    location=location,
                    reported_value=f"{pct_str}% ({k}/{n})",
                    computed_value=f"k={k} > N={n}",
                )
            )
            return

        expected = (k / n) * 100.0
        tol = 0.5 * (10.0 ** (-_decimal_places(pct_str))) + 0.1
        if abs(expected - pct_rep) > tol:
            alerts.append(
                StatisticalAlert(
                    type="ratio_mismatch",
                    severity="high",
                    detail=(
                        f"Proportion discrepancy: reported {pct_str}% ({k}/{n}), "
                        f"whereas {k}/{n} equals exactly {expected:.2f}%."
                        if is_en
                        else f"Discrepancia de proporción: reportado {pct_str}% ({k}/{n}), "
                        f"pero {k}/{n} equivale exactamente a {expected:.2f}%."
                    ),
                    location=location,
                    reported_value=f"{pct_str}% ({k}/{n})",
                    computed_value=f"{expected:.2f}%",
                )
            )

    for m in _PCT_THEN_RATIO_RE.finditer(text):
        _verify_ratio(m.group(1), m.group(2), m.group(3))

    for m in _RATIO_THEN_PCT_RE.finditer(text):
        _verify_ratio(m.group(3), m.group(1), m.group(2))

    for m in _GRIM_PCT_N_RE.finditer(text):
        pct_str, n_str = m.group(1), m.group(2)
        n = int(n_str)
        if not (2 <= n < 100):
            continue

        ctx_start = max(0, m.start() - 45)
        ctx_end = min(len(text), m.end() + 30)
        if _RELATIVE_CHANGE_RE.search(text[ctx_start:ctx_end]):
            continue

        pct_rep = float(pct_str)
        if pct_rep < 0.0 or pct_rep > 100.0:
            continue

        checked += 1
        d = _decimal_places(pct_str)
        tol = 0.5 * (10.0 ** (-d)) + 1e-6

        nearest_k = round((pct_rep / 100.0) * n)
        nearest_k = max(0, min(n, nearest_k))
        possible = any(
            abs((k / n) * 100.0 - pct_rep) <= tol
            for k in range(max(0, nearest_k - 1), min(n, nearest_k + 1) + 1)
        )
        if not possible:
            closest_pct = (nearest_k / n) * 100.0
            alerts.append(
                StatisticalAlert(
                    type="grim_violation",
                    severity="high",
                    detail=(
                        f"GRIM violation: {pct_str}% is mathematically impossible for an integer sample n={n} "
                        f"(nearest integer ratio is {nearest_k}/{n} = {closest_pct:.2f}%)."
                        if is_en
                        else f"Violación GRIM: {pct_str}% es matemáticamente imposible para una muestra entera n={n} "
                        f"(el valor entero más cercano es {nearest_k}/{n} = {closest_pct:.2f}%)."
                    ),
                    location=location,
                    reported_value=f"{pct_str}% (n={n})",
                    computed_value=f"{closest_pct:.2f}% ({nearest_k}/{n})",
                )
            )

    for m in _IMPOSSIBLE_PROP_RE.finditer(text):
        raw_val = m.group(1).replace(" ", "")
        ctx_start = max(0, m.start() - 45)
        ctx_end = min(len(text), m.end() + 35)
        if _RELATIVE_CHANGE_RE.search(text[ctx_start:ctx_end]):
            continue
        try:
            val = float(raw_val)
        except ValueError:
            continue
        if val < 0.0 or val > 100.0:
            checked += 1
            alerts.append(
                StatisticalAlert(
                    type="impossible_percentage",
                    severity="medium",
                    detail=(
                        f'Impossible sample proportion percentage: "{m.group(0)}".'
                        if is_en
                        else f'Porcentaje imposible como proporción muestral: "{m.group(0)}".'
                    ),
                    location=location,
                    reported_value=f"{raw_val}%",
                    computed_value="Valid range [0%, 100%]" if is_en else "Rango válido [0%, 100%]",
                )
            )

    return checked, alerts


def _build_stats_summary(audit: StatisticalAudit, *, language: str = "es") -> str:
    is_en = (language or "es").strip().lower().startswith("en")
    actionable = [a for a in audit.alerts if a.severity in ("medium", "high")]
    lines = [
        (
            f"Deterministic statistical audit (StatCheck/GRIM) — {audit.checked_count} check(s) "
            f"| Status: {'CLEAN' if audit.clean else f'{len(actionable)} actionable alert(s)'}."
            if is_en
            else f"Verificación estadística determinista — {audit.checked_count} comprobación(es) "
            f"| Estado: {'LIMPIO' if audit.clean else f'{len(actionable)} alerta(s) relevantes'}."
        )
    ]
    if actionable:
        lines.append("Statistical alerts (medium/high):" if is_en else "Alertas estadísticas (medium/high):")
        for a in actionable[:8]:
            loc = f" [{a.location}]" if a.location else ""
            lines.append(f"- ({a.severity.upper()} · {a.type}){loc}: {a.detail[:150]}")
    else:
        lines.append(
            "No medium/high statistical inconsistencies detected."
            if is_en
            else "Sin inconsistencias estadísticas de severidad medium/high detectadas."
        )
    return "\n".join(lines)[:1050]


def build_llm_stats_context(
    audit: Optional[StatisticalAudit],
    *,
    language: str = "en",
) -> Optional[str]:
    """Return ONLY summary + medium/high statistical alerts for LLM injection."""
    if audit is None or (audit.checked_count == 0 and not audit.alerts):
        return None
    is_en = (language or "en").strip().lower().startswith("en")
    actionable = [a for a in audit.alerts if a.severity in ("medium", "high")]
    lines = [
        (
            "=== DETERMINISTIC STATISTICAL AUDIT (STATCHECK / GRIM) ==="
            if is_en
            else "=== VERIFICACIÓN ESTADÍSTICA DETERMINISTA (STATCHECK / GRIM) ==="
        ),
        audit.summary,
    ]
    if actionable:
        lines.append(
            "MANDATORY INSTRUCTION: Record the medium/high statistical alerts above in "
            "`reporting_gaps.documented_problems` and mark affected claims CONTRADICTED."
            if is_en
            else "INSTRUCCIÓN OBLIGATORIA: Registra explícitamente las alertas estadísticas medium/high "
            "anteriores en `reporting_gaps.documented_problems` y pondéralas en el veredicto."
        )
    return "\n".join(lines)


def run_statistical_audit(
    pages_text: dict[int, str] | list[str],
    *,
    language: str = "es",
) -> StatisticalAudit:
    """Run deterministic StatCheck & strict GRIM verification across document pages."""
    try:
        if isinstance(pages_text, list):
            indexed_pages = {i + 1: txt for i, txt in enumerate(pages_text)}
        else:
            indexed_pages = dict(pages_text or {})

        is_en = (language or "es").strip().lower().startswith("en")
        if not indexed_pages:
            return StatisticalAudit(
                alerts=[],
                checked_count=0,
                clean=True,
                summary=(
                    "No text available for deterministic statistical verification."
                    if is_en
                    else "Sin texto disponible para verificación estadística determinista."
                ),
            )

        total_checked = 0
        all_alerts: list[StatisticalAlert] = []
        seen_keys: set[tuple[str, Optional[str], Optional[str]]] = set()
        deadline = time.monotonic() + 12.0

        for page_num in sorted(indexed_pages.keys())[:250]:
            if time.monotonic() > deadline:
                break
            raw_text = normalize_locale_decimals((indexed_pages.get(page_num) or "")[:100_000])
            if not raw_text.strip():
                continue
            loc = f"Page {page_num}"

            try:
                c1, a1 = _check_statcheck_on_page(raw_text, loc, is_en=is_en)
                total_checked += c1
                for item in a1:
                    k = (item.type, item.location, item.reported_value)
                    if k not in seen_keys:
                        seen_keys.add(k)
                        all_alerts.append(item)
            except Exception as exc:
                all_alerts.append(
                    StatisticalAlert(
                        type="processing_error",
                        severity="low",
                        detail=f"StatCheck error ({loc}): {exc}" if is_en else f"Error en StatCheck ({loc}): {exc}",
                        location=loc,
                    )
                )

            try:
                c2, a2 = _check_ratios_and_grim_on_page(raw_text, loc, is_en=is_en)
                total_checked += c2
                for item in a2:
                    k = (item.type, item.location, item.reported_value)
                    if k not in seen_keys:
                        seen_keys.add(k)
                        all_alerts.append(item)
            except Exception as exc:
                all_alerts.append(
                    StatisticalAlert(
                        type="processing_error",
                        severity="low",
                        detail=f"GRIM/ratio check error ({loc}): {exc}" if is_en else f"Error en GRIM/ratios ({loc}): {exc}",
                        location=loc,
                    )
                )

        clean = not any(a.severity in ("medium", "high") for a in all_alerts)
        audit = StatisticalAudit(
            alerts=all_alerts[:30],
            checked_count=total_checked,
            clean=clean,
        )
        audit.summary = _build_stats_summary(audit, language=language)
        return audit

    except Exception as exc:
        logger.warning("Unhandled exception in run_statistical_audit: %s", exc)
        return StatisticalAudit(
            alerts=[
                StatisticalAlert(
                    type="processing_error",
                    severity="medium",
                    detail=f"Error no controlado en verificación estadística: {exc}",
                    location="StatsCheck",
                )
            ],
            checked_count=0,
            clean=False,
            summary=f"Verificación estadística interrumpida por error: {exc}"[:300],
        )
