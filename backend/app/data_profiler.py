"""Deterministic dataset profiler & statistical re-analyzer for CSV, TSV, and XLSX tables.

Computes exact row_count (true N), missing counts, numeric descriptive statistics
(mean, std, median, min, max), top-5 categorical frequencies, AND automatically redoes
common statistical analyses directly from raw data (group-by comparisons with Welch's t-test,
Mann-Whitney U, Cohen's d / Hedges' g, one-way ANOVA, Pearson/Spearman correlations,
2x2/contingency Chi-square & Fisher's exact with OR/RR, and data quality / leakage checks).
Strictly fail-safe and memory-bounded (max 50,000 rows, 40 cols, up to 6 Excel sheets).
"""

from __future__ import annotations

import csv
import logging
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

try:
    from scipy import stats as _scipy_stats  # type: ignore[import-untyped]
except Exception:
    _scipy_stats = None

MAX_ROWS = 50_000
MAX_COLS = 40
MAX_XLSX_SHEETS = 6
_TABULAR_EXTENSIONS = frozenset({".csv", ".tsv", ".xlsx"})
_NULL_TOKENS = frozenset({"", "na", "n/a", "nan", "null", "none", "-", "."})
_ID_COL_TOKENS = frozenset({"id", "index", "idx", "row", "subject_id", "patient_id", "sample_id", "uuid"})


class ColumnProfile(BaseModel):
    """Exact deterministic profile of a single dataset column."""

    name: str
    inferred_type: str
    non_null_count: int
    missing_count: int
    mean: Optional[float] = None
    std: Optional[float] = None
    median: Optional[float] = None
    min_val: Optional[float] = None
    max_val: Optional[float] = None
    top_values: dict[str, int] = Field(default_factory=dict)


class DatasetProfile(BaseModel):
    """Structured deterministic profile + statistical re-analysis of a tabular supplement file."""

    filename: str
    row_count: int
    column_count: int
    columns: list[ColumnProfile] = Field(default_factory=list)
    truncated: bool = False
    group_comparisons: list[str] = Field(default_factory=list)
    correlations: list[str] = Field(default_factory=list)
    contingency_tests: list[str] = Field(default_factory=list)
    quality_flags: list[str] = Field(default_factory=list)
    summary: str = ""
    error: Optional[str] = None


def _detect_delimiter(sample: str, suffix: str) -> str:
    if suffix == ".tsv":
        return "\t"
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        if dialect.delimiter in (",", ";", "\t"):
            return dialect.delimiter
    except Exception:
        pass
    counts = {d: sample.count(d) for d in (",", ";", "\t")}
    best = max(counts, key=lambda k: counts[k])
    return best if counts[best] > 0 else ","


def _parse_float(raw: str) -> Optional[float]:
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned.endswith("%"):
        cleaned = cleaned[:-1].strip()
    cleaned = cleaned.replace(",", "") if cleaned.count(",") == 1 and "." in cleaned else cleaned
    try:
        val = float(cleaned)
        if math.isfinite(val):
            return val
    except ValueError:
        return None
    return None


def _is_id_like_column(name: str, parsed_vals: list[Optional[float]], row_count: int) -> bool:
    low = name.strip().lower()
    if low in _ID_COL_TOKENS or low.endswith("_id") or low.startswith("id_"):
        return True
    non_null = [v for v in parsed_vals if v is not None]
    if len(non_null) >= 5 and len(non_null) == row_count:
        if all(float(v).is_integer() for v in non_null[:50]):
            diffs = {non_null[i + 1] - non_null[i] for i in range(min(len(non_null) - 1, 50))}
            if diffs == {1.0}:
                return True
    return False


def _profile_column(name: str, values: list[Optional[str]]) -> tuple[ColumnProfile, list[Optional[float]], list[Optional[str]]]:
    non_null: list[str] = []
    cleaned_raw: list[Optional[str]] = []
    missing = 0
    for v in values:
        if v is None:
            missing += 1
            cleaned_raw.append(None)
            continue
        s = str(v).strip()
        if s.lower() in _NULL_TOKENS:
            missing += 1
            cleaned_raw.append(None)
        else:
            non_null.append(s)
            cleaned_raw.append(s)

    if not non_null:
        return (
            ColumnProfile(
                name=name,
                inferred_type="empty",
                non_null_count=0,
                missing_count=missing,
            ),
            [None] * len(values),
            cleaned_raw,
        )

    parsed_series: list[Optional[float]] = [
        _parse_float(s) if s is not None else None for s in cleaned_raw
    ]
    numeric_vals = [v for v in parsed_series if v is not None]

    if len(numeric_vals) >= max(1, int(len(non_null) * 0.85)):
        mean_v = round(statistics.fmean(numeric_vals), 4)
        std_v = round(statistics.stdev(numeric_vals), 4) if len(numeric_vals) >= 2 else 0.0
        med_v = round(statistics.median(numeric_vals), 4)
        min_v = round(min(numeric_vals), 4)
        max_v = round(max(numeric_vals), 4)
        return (
            ColumnProfile(
                name=name,
                inferred_type="numeric",
                non_null_count=len(non_null),
                missing_count=missing,
                mean=mean_v,
                std=std_v,
                median=med_v,
                min_val=min_v,
                max_val=max_v,
            ),
            parsed_series,
            cleaned_raw,
        )

    counts = Counter(non_null)
    top_5 = {k[:48]: int(v) for k, v in counts.most_common(5)}
    return (
        ColumnProfile(
            name=name,
            inferred_type="categorical",
            non_null_count=len(non_null),
            missing_count=missing,
            top_values=top_5,
        ),
        [None] * len(values),
        cleaned_raw,
    )


def _compute_cohens_d_hedges_g(vals_a: list[float], vals_b: list[float]) -> tuple[Optional[float], Optional[float]]:
    n1, n2 = len(vals_a), len(vals_b)
    if n1 < 2 or n2 < 2:
        return None, None
    s1 = statistics.stdev(vals_a)
    s2 = statistics.stdev(vals_b)
    pooled_var = (((n1 - 1) * (s1 ** 2)) + ((n2 - 1) * (s2 ** 2))) / (n1 + n2 - 2)
    if pooled_var <= 0:
        return None, None
    d = (statistics.fmean(vals_a) - statistics.fmean(vals_b)) / math.sqrt(pooled_var)
    corr = 1.0 - (3.0 / (4.0 * (n1 + n2) - 9.0)) if (4 * (n1 + n2) - 9) > 0 else 1.0
    return round(d, 4), round(d * corr, 4)


def _run_tabular_reanalysis(
    filename: str,
    col_profiles: list[ColumnProfile],
    numeric_series: dict[str, list[Optional[float]]],
    cat_series: dict[str, list[Optional[str]]],
    row_count: int,
    raw_rows_tuples: list[tuple[Optional[str], ...]],
) -> tuple[list[str], list[str], list[str], list[str]]:
    """Deterministically re-run group comparisons, correlations, contingency tests, and quality checks."""
    group_comparisons: list[str] = []
    correlations: list[str] = []
    contingency_tests: list[str] = []
    quality_flags: list[str] = []

    if row_count < 3:
        return group_comparisons, correlations, contingency_tests, quality_flags

    if raw_rows_tuples:
        unique_rows = len(set(raw_rows_tuples))
        dup_count = len(raw_rows_tuples) - unique_rows
        if dup_count > 0:
            dup_pct = (dup_count / len(raw_rows_tuples)) * 100.0
            quality_flags.append(
                f"{filename}: {dup_count} exact duplicate row(s) ({dup_pct:.1f}% of N={row_count})."
            )

    for cp in col_profiles:
        total_cells = cp.non_null_count + cp.missing_count
        if total_cells > 0 and cp.missing_count / total_cells >= 0.20:
            miss_pct = (cp.missing_count / total_cells) * 100.0
            quality_flags.append(
                f"{filename}[{cp.name}]: high missingness {cp.missing_count}/{total_cells} ({miss_pct:.1f}%)."
            )
        if cp.inferred_type == "numeric" and cp.non_null_count >= 5:
            if cp.std == 0.0:
                quality_flags.append(
                    f"{filename}[{cp.name}]: constant numeric column (all values = {cp.mean})."
                )
            elif cp.std and cp.std > 0 and cp.mean is not None:
                vals = [v for v in numeric_series[cp.name] if v is not None]
                extreme = [v for v in vals if abs(v - cp.mean) > 5.0 * cp.std]
                if extreme:
                    quality_flags.append(
                        f"{filename}[{cp.name}]: {len(extreme)} extreme outlier(s) >5 SD (min={cp.min_val}, max={cp.max_val})."
                    )

    group_cols: list[tuple[str, list[Optional[str]], list[str]]] = []
    for cp in col_profiles:
        raw_vals = cat_series.get(cp.name, [])
        distinct = [v for v, cnt in Counter(x for x in raw_vals if x is not None).most_common(10) if cnt >= 2]
        if 2 <= len(distinct) <= 6:
            if cp.inferred_type == "categorical":
                group_cols.append((cp.name, raw_vals, distinct))
            elif cp.inferred_type == "numeric":
                num_distinct = {v for v in numeric_series.get(cp.name, []) if v is not None}
                if 2 <= len(num_distinct) <= 4 and all(float(v).is_integer() for v in num_distinct):
                    group_cols.append((cp.name, raw_vals, distinct))

    outcome_cols: list[str] = [
        cp.name
        for cp in col_profiles
        if cp.inferred_type == "numeric"
        and cp.non_null_count >= 4
        and cp.std is not None
        and cp.std > 0
        and not _is_id_like_column(cp.name, numeric_series[cp.name], row_count)
    ]

    for g_name, g_vals, levels in group_cols[:4]:
        for o_name in outcome_cols[:6]:
            if o_name == g_name:
                continue
            by_group: dict[str, list[float]] = defaultdict(list)
            o_series = numeric_series[o_name]
            for g_v, o_v in zip(g_vals, o_series):
                if g_v is not None and o_v is not None:
                    by_group[g_v].append(o_v)
            valid_levels = [lvl for lvl in levels if len(by_group[lvl]) >= 2]
            if len(valid_levels) < 2:
                continue

            if len(valid_levels) == 2:
                l1, l2 = valid_levels[0], valid_levels[1]
                a, b = by_group[l1], by_group[l2]
                m1, s1 = statistics.fmean(a), statistics.stdev(a)
                m2, s2 = statistics.fmean(b), statistics.stdev(b)
                d_val, g_val = _compute_cohens_d_hedges_g(a, b)
                stat_parts = [
                    f"{l1}(n={len(a)}, mean={m1:.4g}, sd={s1:.4g}) vs {l2}(n={len(b)}, mean={m2:.4g}, sd={s2:.4g})"
                ]
                if _scipy_stats is not None:
                    try:
                        t_res = _scipy_stats.ttest_ind(a, b, equal_var=False)
                        if math.isfinite(float(t_res.statistic)) and math.isfinite(float(t_res.pvalue)):
                            stat_parts.append(f"Welch t={float(t_res.statistic):.3f}, p={float(t_res.pvalue):.4g}")
                    except Exception:
                        pass
                    try:
                        u_res = _scipy_stats.mannwhitneyu(a, b, alternative="two-sided")
                        if math.isfinite(float(u_res.pvalue)):
                            stat_parts.append(f"MWU p={float(u_res.pvalue):.4g}")
                    except Exception:
                        pass
                if d_val is not None:
                    stat_parts.append(f"d={d_val}, g={g_val}")
                group_comparisons.append(f"{filename}[{o_name} by {g_name}]: " + "; ".join(stat_parts))
            else:
                grp_arrays = [by_group[lvl] for lvl in valid_levels]
                grp_desc = ", ".join(
                    f"{lvl}(n={len(by_group[lvl])}, mean={statistics.fmean(by_group[lvl]):.4g})"
                    for lvl in valid_levels[:5]
                )
                anova_part = ""
                if _scipy_stats is not None:
                    try:
                        f_res = _scipy_stats.f_oneway(*grp_arrays)
                        if math.isfinite(float(f_res.statistic)) and math.isfinite(float(f_res.pvalue)):
                            anova_part = f"; ANOVA F={float(f_res.statistic):.3f}, p={float(f_res.pvalue):.4g}"
                    except Exception:
                        pass
                group_comparisons.append(f"{filename}[{o_name} by {g_name}]: {grp_desc}{anova_part}")

            if len(group_comparisons) >= 12:
                break
        if len(group_comparisons) >= 12:
            break

    if _scipy_stats is not None and len(outcome_cols) >= 2:
        for i in range(min(len(outcome_cols), 6)):
            for j in range(i + 1, min(len(outcome_cols), 6)):
                c1, c2 = outcome_cols[i], outcome_cols[j]
                pairs = [
                    (a, b)
                    for a, b in zip(numeric_series[c1], numeric_series[c2])
                    if a is not None and b is not None
                ]
                if len(pairs) < 5:
                    continue
                xs = [p[0] for p in pairs]
                ys = [p[1] for p in pairs]
                if len(set(xs)) < 2 or len(set(ys)) < 2:
                    continue
                try:
                    pr = _scipy_stats.pearsonr(xs, ys)
                    sr = _scipy_stats.spearmanr(xs, ys)
                    r_val, p_val = float(pr.statistic), float(pr.pvalue)
                    rho_val, sp_val = float(sr.statistic), float(sr.pvalue)
                    if not (math.isfinite(r_val) and math.isfinite(p_val)):
                        continue
                    correlations.append(
                        f"{filename}[{c1} vs {c2}, n={len(pairs)}]: "
                        f"Pearson r={r_val:.4f} (p={p_val:.4g}), Spearman rho={rho_val:.4f} (p={sp_val:.4g})"
                    )
                    if abs(r_val) >= 0.995:
                        quality_flags.append(
                            f"{filename}[{c1}, {c2}]: near-perfect collinearity/leakage (r={r_val:.4f})."
                        )
                except Exception:
                    continue
                if len(correlations) >= 8:
                    break
            if len(correlations) >= 8:
                break

    if len(group_cols) >= 2:
        for i in range(min(len(group_cols), 4)):
            for j in range(i + 1, min(len(group_cols), 4)):
                g1_name, g1_vals, g1_lvls = group_cols[i]
                g2_name, g2_vals, g2_lvls = group_cols[j]
                if len(g1_lvls) > 4 or len(g2_lvls) > 4:
                    continue
                table: list[list[int]] = []
                for l1 in g1_lvls:
                    row_counts = [
                        sum(1 for a, b in zip(g1_vals, g2_vals) if a == l1 and b == l2)
                        for l2 in g2_lvls
                    ]
                    table.append(row_counts)
                total_n = sum(sum(r) for r in table)
                if total_n < 4:
                    continue
                row_descs = []
                for idx_r, l1 in enumerate(g1_lvls):
                    r_sum = sum(table[idx_r])
                    if r_sum > 0:
                        c0 = table[idx_r][0]
                        row_descs.append(f"{l1}: {g2_lvls[0]}={c0}/{r_sum} ({(c0 / r_sum) * 100:.1f}%)")
                extra = ""
                if _scipy_stats is not None:
                    try:
                        if len(g1_lvls) == 2 and len(g2_lvls) == 2:
                            or_val, p_fish = _scipy_stats.fisher_exact(table)
                            r0_sum, r1_sum = sum(table[0]), sum(table[1])
                            rr_part = ""
                            if r0_sum > 0 and r1_sum > 0 and table[1][0] > 0:
                                rr = (table[0][0] / r0_sum) / (table[1][0] / r1_sum)
                                rr_part = f", RR={rr:.3f}"
                            or_str = f"{float(or_val):.3f}" if math.isfinite(float(or_val)) else "inf"
                            extra = f"; Fisher exact p={float(p_fish):.4g}, OR={or_str}{rr_part}"
                        else:
                            chi2_val, p_chi, _dof, _exp = _scipy_stats.chi2_contingency(table)
                            extra = f"; chi2={float(chi2_val):.3f}, p={float(p_chi):.4g}"
                    except Exception:
                        pass
                contingency_tests.append(
                    f"{filename}[{g1_name} x {g2_name}, n={total_n}]: " + ", ".join(row_descs) + extra
                )
                if len(contingency_tests) >= 6:
                    break
            if len(contingency_tests) >= 6:
                break

    return group_comparisons, correlations, contingency_tests, quality_flags


def _build_dataset_summary(profile: DatasetProfile, *, language: str = "es") -> str:
    is_en = (language or "es").strip().lower().startswith("en")
    if profile.error:
        return (
            f"Dataset '{profile.filename}': profiling error ({profile.error})."
            if is_en
            else f"Dataset '{profile.filename}': error al perfilar ({profile.error})."
        )

    trunc_note = (
        " (truncated at read limit)"
        if (profile.truncated and is_en)
        else " (truncado al límite de lectura)"
        if profile.truncated
        else ""
    )
    lines: list[str] = [
        (
            f"Dataset '{profile.filename}' — True N = {profile.row_count} rows, {profile.column_count} cols{trunc_note}:"
            if is_en
            else f"Dataset '{profile.filename}' — N real = {profile.row_count} filas, {profile.column_count} columnas{trunc_note}:"
        )
    ]
    for col in profile.columns[:18]:
        miss_label = "missing" if is_en else "faltantes"
        miss_str = f", {miss_label}={col.missing_count}" if col.missing_count > 0 else ""
        if col.inferred_type == "numeric":
            lines.append(
                f"- {col.name} [num, n={col.non_null_count}{miss_str}]: "
                f"mean={col.mean}, std={col.std}, median={col.median}, min={col.min_val}, max={col.max_val}"
            )
        elif col.inferred_type == "categorical":
            top_str = ", ".join(f"{k}:{v}" for k, v in list(col.top_values.items())[:4])
            lines.append(f"- {col.name} [cat, n={col.non_null_count}{miss_str}]: top=[{top_str}]")
        else:
            empty_lbl = "empty" if is_en else "vacía"
            lines.append(f"- {col.name} [{empty_lbl}, {miss_label}={col.missing_count}]")

    if len(profile.columns) > 18:
        lines.append(
            f"... and {len(profile.columns) - 18} additional column(s)."
            if is_en
            else f"... y {len(profile.columns) - 18} columna(s) adicionales."
        )

    if profile.group_comparisons:
        lines.append("Recomputed group comparisons:" if is_en else "Comparaciones por grupo recalculadas:")
        for gc in profile.group_comparisons[:8]:
            lines.append(f"  * {gc}")

    if profile.contingency_tests:
        lines.append("Recomputed contingency/rate tests:" if is_en else "Tablas de contingencia recalculadas:")
        for ct in profile.contingency_tests[:5]:
            lines.append(f"  * {ct}")

    if profile.correlations:
        lines.append("Recomputed correlations:" if is_en else "Correlaciones recalculadas:")
        for corr in profile.correlations[:6]:
            lines.append(f"  * {corr}")

    if profile.quality_flags:
        lines.append("Data quality flags:" if is_en else "Alertas de calidad de datos:")
        for qf in profile.quality_flags[:5]:
            lines.append(f"  * {qf}")

    return "\n".join(lines)[:2800]


def _finalize_profile(
    filename: str,
    raw_fields: list[str],
    col_buckets: list[list[Optional[str]]],
    row_count: int,
    truncated: bool,
    raw_rows_tuples: list[tuple[Optional[str], ...]],
    *,
    language: str = "es",
) -> DatasetProfile:
    col_profiles: list[ColumnProfile] = []
    numeric_series: dict[str, list[Optional[float]]] = {}
    cat_series: dict[str, list[Optional[str]]] = {}

    for i, field_name in enumerate(raw_fields):
        cp, num_vals, cat_vals = _profile_column(field_name, col_buckets[i])
        col_profiles.append(cp)
        numeric_series[field_name] = num_vals
        cat_series[field_name] = cat_vals

    group_comps, corrs, contingencies, q_flags = _run_tabular_reanalysis(
        filename,
        col_profiles,
        numeric_series,
        cat_series,
        row_count,
        raw_rows_tuples,
    )

    profile = DatasetProfile(
        filename=filename,
        row_count=row_count,
        column_count=len(raw_fields),
        columns=col_profiles,
        truncated=truncated,
        group_comparisons=group_comps,
        correlations=corrs,
        contingency_tests=contingencies,
        quality_flags=q_flags,
    )
    profile.summary = _build_dataset_summary(profile, language=language)
    return profile


def _profile_csv_or_tsv(path: Path, *, language: str = "es") -> DatasetProfile:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if not text.strip():
        return DatasetProfile(
            filename=path.name,
            row_count=0,
            column_count=0,
            columns=[],
            error="Empty tabular file." if language.startswith("en") else "Archivo tabular vacío.",
            summary=f"Dataset '{path.name}': empty file." if language.startswith("en") else f"Dataset '{path.name}': archivo vacío.",
        )

    sample = "\n".join(text.splitlines()[:15])
    delimiter = _detect_delimiter(sample, path.suffix.lower())
    reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
    raw_fields = [f.strip() for f in (reader.fieldnames or []) if f is not None and f.strip()]

    if not raw_fields:
        return DatasetProfile(
            filename=path.name,
            row_count=0,
            column_count=0,
            columns=[],
            error="No valid headers detected." if language.startswith("en") else "No se detectaron encabezados válidos.",
            summary=f"Dataset '{path.name}': no valid headers." if language.startswith("en") else f"Dataset '{path.name}': sin encabezados válidos.",
        )

    truncated = False
    if len(raw_fields) > MAX_COLS:
        raw_fields = raw_fields[:MAX_COLS]
        truncated = True

    col_buckets: list[list[Optional[str]]] = [[] for _ in raw_fields]
    raw_rows_tuples: list[tuple[Optional[str], ...]] = []
    row_count = 0

    for row in reader:
        if row_count >= MAX_ROWS:
            truncated = True
            break
        row_count += 1
        vals_tuple: list[Optional[str]] = []
        for idx, col in enumerate(raw_fields):
            val = row.get(col)
            col_buckets[idx].append(val)
            if row_count <= 10_000:
                vals_tuple.append(val.strip() if isinstance(val, str) else val)
        if row_count <= 10_000:
            raw_rows_tuples.append(tuple(vals_tuple))

    return _finalize_profile(
        path.name,
        raw_fields,
        col_buckets,
        row_count,
        truncated,
        raw_rows_tuples,
        language=language,
    )


def _profile_xlsx_all_sheets(path: Path, *, language: str = "es") -> list[DatasetProfile]:
    try:
        import openpyxl  # type: ignore[import-untyped]
    except ImportError:
        return [
            DatasetProfile(
                filename=path.name,
                row_count=0,
                column_count=0,
                columns=[],
                error="openpyxl unavailable" if language.startswith("en") else "openpyxl no disponible",
                summary=f"Dataset '{path.name}': openpyxl unavailable to read .xlsx.",
            )
        ]

    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    profiles: list[DatasetProfile] = []
    try:
        sheet_names = list(wb.sheetnames)[:MAX_XLSX_SHEETS]
        if not sheet_names:
            return [
                DatasetProfile(
                    filename=path.name,
                    row_count=0,
                    column_count=0,
                    columns=[],
                    error="Workbook contains no sheets.",
                )
            ]

        for s_idx, sheet_name in enumerate(sheet_names):
            ws = wb[sheet_name]
            display_name = path.name if s_idx == 0 else f"{path.name}[{sheet_name}]"
            rows_iter = ws.iter_rows(values_only=True)
            try:
                header_row = next(rows_iter)
            except StopIteration:
                if s_idx == 0:
                    profiles.append(
                        DatasetProfile(
                            filename=display_name,
                            row_count=0,
                            column_count=0,
                            columns=[],
                            error="Empty .xlsx sheet.",
                        )
                    )
                continue

            raw_fields = [
                str(h).strip() if h is not None and str(h).strip() else f"col_{i + 1}"
                for i, h in enumerate(header_row)
            ]
            truncated = False
            if len(raw_fields) > MAX_COLS:
                raw_fields = raw_fields[:MAX_COLS]
                truncated = True

            col_buckets: list[list[Optional[str]]] = [[] for _ in raw_fields]
            raw_rows_tuples: list[tuple[Optional[str], ...]] = []
            row_count = 0
            for r in rows_iter:
                if row_count >= MAX_ROWS:
                    truncated = True
                    break
                if r is None or all(v is None or str(v).strip() == "" for v in r[: len(raw_fields)]):
                    continue
                row_count += 1
                row_t: list[Optional[str]] = []
                for idx in range(len(raw_fields)):
                    val = r[idx] if idx < len(r) else None
                    sval = None if val is None else str(val)
                    col_buckets[idx].append(sval)
                    if row_count <= 10_000:
                        row_t.append(sval.strip() if sval is not None else None)
                if row_count <= 10_000:
                    raw_rows_tuples.append(tuple(row_t))

            profiles.append(
                _finalize_profile(
                    display_name,
                    raw_fields,
                    col_buckets,
                    row_count,
                    truncated,
                    raw_rows_tuples,
                    language=language,
                )
            )
    finally:
        wb.close()

    return profiles


def profile_datasets(
    supplement_paths: Optional[list[Path]],
    *,
    language: str = "es",
) -> list[DatasetProfile]:
    """Profile and statistically re-analyze all attached CSV/TSV/XLSX files deterministically."""
    profiles: list[DatasetProfile] = []
    for raw_path in supplement_paths or []:
        path = Path(raw_path)
        suffix = path.suffix.lower()
        if suffix not in _TABULAR_EXTENSIONS or not path.is_file():
            continue
        try:
            if suffix == ".xlsx":
                profiles.extend(_profile_xlsx_all_sheets(path, language=language))
            else:
                profiles.append(_profile_csv_or_tsv(path, language=language))
        except Exception as exc:
            logger.warning("Failed to profile dataset %s: %s", path.name, exc)
            profiles.append(
                DatasetProfile(
                    filename=path.name,
                    row_count=0,
                    column_count=0,
                    columns=[],
                    error=str(exc),
                    summary=f"Dataset '{path.name}': profiling error ({exc}).",
                )
            )
    return profiles


def build_llm_datasets_context(
    profiles: Optional[list[DatasetProfile]],
    *,
    language: str = "en",
) -> Optional[str]:
    """Build compact LLM context block with exact N, column stats, and recomputed statistical tests."""
    if not profiles:
        return None
    is_en = (language or "en").strip().lower().startswith("en")
    lines = [
        (
            "=== DETERMINISTIC DATASET PROFILING & STATISTICAL RE-ANALYSIS (RAW DATA) ==="
            if is_en
            else "=== PERFILADO DETERMINISTA Y RE-ANÁLISIS ESTADÍSTICO DE DATASETS ADJUNTOS ==="
        )
    ]
    for prof in profiles:
        lines.append(prof.summary or f"Dataset '{prof.filename}': N={prof.row_count}")
    lines.append(
        (
            "MANDATORY INSTRUCTION: Contrast every claim, table, p-value, effect size, and sample size "
            "in the manuscript against these recomputed values from the raw dataset(s). Cite the exact "
            "dataset filename and column/test when confirming or contradicting a claim."
            if is_en
            else "INSTRUCCIÓN OBLIGATORIA: Contrasta cada afirmación, tabla, p-value, tamaño del efecto y N "
            "del manuscrito contra estos cálculos reales del dataset adjunto, citando el archivo y columna exactos."
        )
    )
    return "\n".join(lines)
