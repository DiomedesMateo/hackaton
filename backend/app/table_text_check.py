"""Deterministic Table-Text Consistency checker.

Contrasts numeric claims in priority prose sections (Abstract, Results, Discussion)
against structured Markdown tables extracted by `pdf_parser.py`, flagging value,
percentage, sample-size, and sign/direction discrepancies with low false-positive rate.
Strictly fail-safe with an internal time budget.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from app.stats_check import normalize_locale_decimals

logger = logging.getLogger(__name__)


class TableTextAlert(BaseModel):
    """Single numeric discrepancy between manuscript prose and an extracted table."""

    type: Literal[
        "value_mismatch",
        "percentage_mismatch",
        "sample_size_mismatch",
        "missing_in_table",
        "direction_mismatch",
        "processing_error",
    ]
    severity: Literal["low", "medium", "high"]
    detail: str
    text_location: Optional[str] = None
    table_location: Optional[str] = None
    reported_in_text: Optional[str] = None
    found_in_table: Optional[str] = None


class TableTextAudit(BaseModel):
    """Aggregated deterministic table-vs-text consistency report."""

    alerts: list[TableTextAlert] = Field(default_factory=list)
    checked_claims: int = 0
    clean: bool = True
    summary: str = ""


_PRIORITY_SECTIONS: tuple[str, ...] = ("Abstract", "Background", "Methods", "Results", "Discussion", "Conclusion")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚÑ0-9])")
_NUM_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*(%)?(?![A-Za-z0-9_])")
_SAMPLE_N_RE = re.compile(r"\b[nN]\s*=\s*(\d+(?:,\d{3})*)\b")
_WORD_RE = re.compile(r"[a-z0-9áéíóúñü]{3,}", re.IGNORECASE)
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "were",
        "was",
        "are",
        "had",
        "have",
        "has",
        "table",
        "tabla",
        "fig",
        "figure",
        "results",
        "showed",
        "found",
        "observed",
        "reported",
        "between",
        "across",
        "among",
        "than",
        "compared",
        "group",
        "groups",
        "mean",
        "total",
        "para",
        "con",
        "los",
        "las",
        "del",
        "por",
        "una",
        "uno",
        "como",
        "entre",
        "sobre",
        "fue",
        "fueron",
    }
)
_NON_METRIC_PREFIX_RE = re.compile(
    r"\b(?:tabla|table|fig(?:ura|ure)?\.?|secci[oó]n|section|appendix|ap[eé]ndice|supplement|suplemento|"
    r"grupo|group|d[ií]a|day|week|semana|month|mes|year|a[ñn]o|hour|hora|"
    r"fase|phase|modelo|model|per[ií]odo|period|p[aá]g(?:ina)?\.?|page|exp(?:erimento|eriment)?\.?|"
    r"type|tipo|subtype|subtipo|grade|grado|stage|estadio|etapa|class|clase|level|nivel|tier|"
    r"cohort|cohorte|arm|brazo|site|sitio|study|estudio|trial|ensayo|cluster|variant|variante|"
    r"isoform|isoforma|subunit|subunidad|complex|complejo|pathway|step|paso|part|parte|version|"
    r"exon|intron|chromosome|chr|factor|receptor|channel|protein|prote[ií]na|gene|gen|enzyme|enzima|"
    r"dehydrogenase|kinase|synthase|reductase|transferase|polymerase|interleukin|caspase|cyclin|collagen|tubulin|"
    r"batch|lote|run|round|wave|visit|visita|layer|capa|block|bloque|band|test|prueba|task|tarea|item)\s*$",
    re.IGNORECASE,
)
_TECH_NAME_SUFFIX_RE = re.compile(
    r"\b[A-Za-zÁÉÍÓÚÑÜáéíóúñü]{4,}(?:ase|in|ol|ide|ate|one|gen|oid|ome|ism|itis|osis)\s+$",
    re.IGNORECASE,
)
_UNIT_RE = re.compile(
    r"\b(cm|mm|km|nm|um|µm|mg|ml|µl|ul|kg|db|hz|khz|mhz|ghz|ms|mmol|ug|µg|mol|"
    r"kpa|mpa|gpa|ev|kev|mev|gev|auroc|auc|rmse|mae|mape|bleu|rouge|f1|usd|bps)\b",
    re.IGNORECASE,
)
_POSITIVE_DIR_RE = re.compile(
    r"\b(?:increas(?:e[ds]?|ing)|higher|improv(?:e[ds]?|ement)|gain(?:ed|s)?|ris(?:e[ns]?|ing)|positive|aumento|incremento|mejor[aó]|mayor)\b",
    re.IGNORECASE,
)
_NEGATIVE_DIR_RE = re.compile(
    r"\b(?:decreas(?:e[ds]?|ing)|lower|reduc(?:e[ds]?|tion)|declin(?:e[ds]?|ing)|drop(?:ped|s)?|negative|disminuci[oó]n|reducci[oó]n|menor)\b",
    re.IGNORECASE,
)


def _decimal_places(num_str: str) -> int:
    cleaned = num_str.replace(",", "").lstrip("+-")
    if "." not in cleaned:
        return 0
    return len(cleaned.split(".", 1)[1])


def _content_tokens(text: str) -> set[str]:
    return {
        w.lower()
        for w in _WORD_RE.findall(text or "")
        if w.lower() not in _STOPWORDS and not w.isdigit()
    }


class _ParsedTableEntry:
    __slots__ = ("table_label", "headers", "rows")

    def __init__(self, table_label: str, headers: list[str], rows: list[list[str]]) -> None:
        self.table_label = table_label
        self.headers = headers
        self.rows = rows


def _parse_markdown_table(md: str, table_label: str) -> Optional[_ParsedTableEntry]:
    lines = [ln.strip() for ln in (md or "").splitlines() if ln.strip().startswith("|")]
    if len(lines) < 3:
        return None

    def _split_row(line: str) -> list[str]:
        parts = [c.strip() for c in line.strip("|").split("|")]
        return parts

    headers = _split_row(lines[0])
    data_rows: list[list[str]] = []
    for ln in lines[2:]:
        cells = _split_row(ln)
        if any(cells):
            data_rows.append(cells)

    if not headers or not data_rows:
        return None
    return _ParsedTableEntry(table_label=table_label, headers=headers, rows=data_rows)


def _extract_cell_numbers(cell: str) -> list[tuple[float, bool, str]]:
    """Return list of (value, is_percent, raw_str) extracted from a table cell."""
    out: list[tuple[float, bool, str]] = []
    normalized_cell = normalize_locale_decimals(cell or "")
    for m in _NUM_TOKEN_RE.finditer(normalized_cell):
        raw_num = m.group(1)
        is_pct = bool(m.group(2))
        try:
            val = float(raw_num.replace(",", ""))
            out.append((val, is_pct, m.group(0).strip()))
        except ValueError:
            continue
    return out


def _build_table_text_summary(audit: TableTextAudit, *, language: str = "es") -> str:
    is_en = (language or "es").strip().lower().startswith("en")
    actionable = [a for a in audit.alerts if a.severity in ("medium", "high")]
    lines = [
        (
            f"Deterministic Table-Text Consistency — {audit.checked_claims} comparison(s) "
            f"| Status: {'CLEAN' if audit.clean else f'{len(actionable)} actionable discrepancy(ies)'}."
            if is_en
            else f"Consistencia Texto–Tablas determinista — {audit.checked_claims} comparación(es) "
            f"| Estado: {'LIMPIO' if audit.clean else f'{len(actionable)} discrepancia(s) relevantes'}."
        )
    ]
    if actionable:
        lines.append(
            "Text vs. table discrepancies (medium/high):"
            if is_en
            else "Discrepancias texto vs. tabla (medium/high):"
        )
        for a in actionable[:6]:
            loc = f" [{a.text_location or 'Text'} vs. {a.table_location or 'Table'}]"
            lines.append(f"- ({a.severity.upper()} · {a.type}){loc}: {a.detail[:150]}")
    else:
        lines.append(
            "No actionable numeric discrepancies detected between prose and tables."
            if is_en
            else "No se detectaron discrepancias numéricas relevantes entre texto y tablas."
        )
    return "\n".join(lines)[:1150]


def build_llm_table_text_context(
    audit: Optional[TableTextAudit],
    *,
    language: str = "en",
) -> Optional[str]:
    """Return ONLY summary + medium/high table-text alerts for LLM injection."""
    if audit is None or (audit.checked_claims == 0 and not audit.alerts):
        return None
    is_en = (language or "en").strip().lower().startswith("en")
    actionable = [a for a in audit.alerts if a.severity in ("medium", "high")]
    lines = [
        (
            "=== DETERMINISTIC TABLE-TEXT CONSISTENCY ==="
            if is_en
            else "=== CONSISTENCIA TEXTO–TABLAS DETERMINISTA ==="
        ),
        audit.summary,
    ]
    if actionable:
        lines.append(
            "CONTEXTUAL VERIFICATION ALERT: Potential prose-vs-table numeric mismatches were flagged above. "
            "BEFORE marking any claim CONTRADICTED, confirm that both the prose statement and the table cell "
            "refer to the EXACT same cohort/screen, denominator, and metric (do NOT flag valid sub-cohort vs. "
            "full-cohort counts or rounding within ±1%). Only report confirmed contradictions in "
            "`reporting_gaps.documented_problems`."
            if is_en
            else "ALERTA DE VERIFICACIÓN CONTEXTUAL: Se detectaron posibles discrepancias numéricas texto–tabla arriba. "
            "ANTES de marcar un hallazgo como CONTRADICTED, confirma que el texto y la tabla se refieran exactamente "
            "a la misma cohorte/muestra, denominador y métrica (no marques diferencias válidas entre subcohortes o "
            "redondeo de ±1%). Registra únicamente contradicciones confirmadas en `reporting_gaps.documented_problems`."
        )
    return "\n".join(lines)


def _find_sentence_page(sentence: str, pages_text: Optional[dict[int, str]]) -> Optional[int]:
    if not pages_text or not sentence:
        return None
    probe = re.sub(r"\s+", " ", normalize_locale_decimals(sentence).lower()).strip()[:70]
    if len(probe) < 12:
        return None
    for pnum, ptxt in pages_text.items():
        norm_page = re.sub(r"\s+", " ", normalize_locale_decimals(ptxt or "").lower())
        if probe in norm_page:
            return pnum
    return None


def run_table_text_audit(
    sections: dict[str, str],
    tables: list[Any],
    claims: Optional[list[Any]] = None,
    *,
    pages_text: Optional[dict[int, str]] = None,
    language: str = "es",
    timeout_seconds: float = 8.0,
) -> TableTextAudit:
    """Compare numeric prose statements in Abstract/Results/Discussion against parsed tables."""
    is_en = (language or "es").strip().lower().startswith("en")
    try:
        if not tables:
            return TableTextAudit(
                alerts=[],
                checked_claims=0,
                clean=True,
                summary=(
                    "No tables were extracted from the PDF for prose-table cross-checking."
                    if is_en
                    else "No se extrajeron tablas del PDF para contrastar con el texto."
                ),
            )

        deadline = time.monotonic() + timeout_seconds
        parsed_tables: list[_ParsedTableEntry] = []
        for idx, tbl in enumerate(tables[:16], start=1):
            md = getattr(tbl, "markdown", None) if not isinstance(tbl, dict) else tbl.get("markdown")
            page = getattr(tbl, "page", None) if not isinstance(tbl, dict) else tbl.get("page")
            if not md:
                continue
            label = f"Table {idx} (p. {page})" if page else f"Table {idx}"
            entry = _parse_markdown_table(str(md), label)
            if entry is not None:
                parsed_tables.append(entry)

        if not parsed_tables:
            return TableTextAudit(
                alerts=[],
                checked_claims=0,
                clean=True,
                summary=(
                    "Extracted tables contained no comparable numeric rows."
                    if is_en
                    else "Las tablas extraídas no contenían filas numéricas comparables."
                ),
            )

        indexed_rows: list[tuple[str, str, set[str], list[tuple[str, float, bool, str]]]] = []
        table_n_values: list[tuple[str, str, int, set[str]]] = []

        for tbl in parsed_tables:
            header_tokens = [_content_tokens(h) for h in tbl.headers]
            for r_idx, row in enumerate(tbl.rows):
                row_label = row[0] if row else f"row_{r_idx + 1}"
                row_toks = _content_tokens(row_label)
                if not row_toks:
                    continue
                nums: list[tuple[str, float, bool, str]] = []
                for c_idx in range(1, len(row)):
                    col_name = tbl.headers[c_idx] if c_idx < len(tbl.headers) else f"col_{c_idx}"
                    col_is_pct = "%" in col_name or "percent" in col_name.lower() or "rate" in col_name.lower()
                    col_is_n = col_name.strip().lower() in {"n", "sample", "sample size", "total", "count"}
                    for val, is_pct, raw in _extract_cell_numbers(row[c_idx]):
                        eff_pct = is_pct or col_is_pct
                        nums.append((col_name, val, eff_pct, raw))
                        if col_is_n and val >= 2 and float(val).is_integer():
                            table_n_values.append(
                                (tbl.table_label, f"{row_label} / {col_name}", int(val), row_toks | header_tokens[c_idx])
                            )
                if nums:
                    indexed_rows.append((tbl.table_label, row_label, row_toks, nums))

        prose_items: list[tuple[str, str]] = []
        for sec_name in _PRIORITY_SECTIONS:
            sec_text = (sections or {}).get(sec_name) or ""
            if not sec_text.strip():
                continue
            for sent in _SENTENCE_SPLIT_RE.split(normalize_locale_decimals(sec_text[:25_000])):
                cleaned = " ".join(sent.split()).strip()
                if len(cleaned) >= 18 and _NUM_TOKEN_RE.search(cleaned):
                    prose_items.append((sec_name, cleaned))

        for claim in claims or []:
            c_text = getattr(claim, "text", None)
            c_sec = getattr(getattr(claim, "source_span", None), "section", None) or "Claim"
            if c_text:
                norm_c_text = normalize_locale_decimals(str(c_text))
                if _NUM_TOKEN_RE.search(norm_c_text):
                    prose_items.append((str(c_sec), norm_c_text))

        alerts: list[TableTextAlert] = []
        seen_alert_keys: set[tuple[str, Optional[str], Optional[str], Optional[str]]] = set()
        checked_claims = 0

        for sec_name, sent in prose_items:
            if time.monotonic() > deadline or len(alerts) >= 20:
                break

            sent_toks = _content_tokens(sent)
            if not sent_toks:
                continue

            for n_match in _SAMPLE_N_RE.finditer(sent):
                try:
                    n_text = int(n_match.group(1).replace(",", ""))
                except ValueError:
                    continue
                if n_text < 5:
                    continue
                for tbl_lbl, row_col_lbl, n_tbl, row_toks in table_n_values:
                    shared = sent_toks & row_toks
                    if len(shared) < 1:
                        continue
                    if "total" in row_toks and "total" not in sent_toks and "overall" not in sent_toks:
                        continue
                    if len(shared) >= 2 or (len(row_toks) == 1 and len(shared) == 1):
                        checked_claims += 1
                        if n_text != n_tbl:
                            rel_diff = abs(n_text - n_tbl) / max(n_tbl, 1)
                            sev: Literal["low", "medium", "high"] = "high" if rel_diff >= 0.10 else "medium"
                            pg = _find_sentence_page(sent, pages_text)
                            text_loc = f"{sec_name}, p. {pg}" if pg else sec_name
                            key = ("sample_size_mismatch", sec_name, tbl_lbl, f"{n_text}:{n_tbl}")
                            if key not in seen_alert_keys:
                                seen_alert_keys.add(key)
                                alerts.append(
                                    TableTextAlert(
                                        type="sample_size_mismatch",
                                        severity=sev,
                                        detail=(
                                            f"Sample size mismatch for '{row_col_lbl}': "
                                            f"{text_loc} reports N={n_text}, whereas {tbl_lbl} shows N={n_tbl}."
                                            if is_en
                                            else f"Tamaño muestral inconsistente para '{row_col_lbl}': "
                                            f"el texto en {text_loc} reporta N={n_text}, pero {tbl_lbl} muestra N={n_tbl}."
                                        ),
                                        text_location=text_loc,
                                        table_location=f"{tbl_lbl} · {row_col_lbl}",
                                        reported_in_text=f"N={n_text}",
                                        found_in_table=f"N={n_tbl}",
                                    )
                                )
                        break

            scored_rows: list[tuple[int, int, tuple[str, str, set[str], list[tuple[str, float, bool, str]]]]] = []
            sent_units = {u.lower() for u in _UNIT_RE.findall(sent)}
            for entry in indexed_rows:
                tbl_lbl, row_lbl, row_toks, nums = entry
                r_overlap = len(sent_toks & row_toks)
                if r_overlap < 2 and not (len(row_toks) == 1 and r_overlap == 1):
                    continue
                col_toks_union: set[str] = set()
                col_units_union: set[str] = set()
                for col_name, _v, _ip, _raw in nums:
                    col_toks_union |= _content_tokens(col_name)
                    col_units_union |= {u.lower() for u in _UNIT_RE.findall(col_name)}
                c_overlap = len(sent_toks & col_toks_union) + len(sent_units & col_units_union)
                scored_rows.append((r_overlap, c_overlap, entry))

            if not scored_rows:
                continue

            scored_rows.sort(key=lambda item: (item[0] + item[1] * 2, item[1], item[0]), reverse=True)
            best_r_ov, best_c_ov, best_row = scored_rows[0]
            tbl_lbl, row_lbl, row_toks, row_nums = best_row
            tied_rows = [e for r_ov, c_ov, e in scored_rows if r_ov >= best_r_ov]

            sent_nums: list[tuple[float, bool, str]] = []
            for m in _NUM_TOKEN_RE.finditer(sent):
                raw_n = m.group(1)
                is_pct = bool(m.group(2))
                prefix_short = sent[max(0, m.start() - 8) : m.start()].lower()
                prefix_long = sent[max(0, m.start() - 18) : m.start()]
                if (
                    re.search(r"\bp\s*[<>=≤≥]\s*$", prefix_short)
                    or re.search(r"\bn\s*=\s*$", prefix_short)
                    or _NON_METRIC_PREFIX_RE.search(prefix_long)
                ):
                    continue
                try:
                    val = float(raw_n.replace(",", ""))
                except ValueError:
                    continue
                if not is_pct and 1900 <= val <= 2035 and float(val).is_integer():
                    continue
                if (
                    not is_pct
                    and float(val).is_integer()
                    and 1 <= val <= 9
                    and _TECH_NAME_SUFFIX_RE.search(sent[max(0, m.start() - 32) : m.start()])
                ):
                    continue
                if (
                    not is_pct
                    and float(val).is_integer()
                    and 1 <= val <= 30
                    and sent[m.end() :].strip() == "."
                ):
                    continue
                sent_nums.append((val, is_pct, m.group(0).strip()))

            if not sent_nums:
                continue

            sent_has_pos = bool(_POSITIVE_DIR_RE.search(sent))
            sent_has_neg = bool(_NEGATIVE_DIR_RE.search(sent))

            for s_val, s_is_pct, s_raw in sent_nums:
                same_kind_cells = [
                    (col_name, t_val, t_raw)
                    for col_name, t_val, t_is_pct, t_raw in row_nums
                    if t_is_pct == s_is_pct
                ]
                if not same_kind_cells:
                    continue

                narrowed = [
                    c
                    for c in same_kind_cells
                    if (_content_tokens(c[0]) & sent_toks)
                    or (sent_units and ({u.lower() for u in _UNIT_RE.findall(c[0])} & sent_units))
                ]
                target_cells = narrowed if narrowed else same_kind_cells

                if not s_is_pct and not narrowed:
                    continue

                checked_claims += 1
                tol = 0.5 * (10.0 ** (-_decimal_places(s_raw.rstrip("%")))) + 0.05

                if any(abs(s_val - t_val) <= tol for _, t_val, _ in target_cells):
                    continue
                if any(
                    abs(s_val - t_val) <= tol
                    for _, _, _, other_nums in tied_rows
                    for _, t_val, t_is_pct, _ in other_nums
                    if t_is_pct == s_is_pct
                ):
                    continue

                closest_col, closest_val, closest_raw = min(
                    target_cells, key=lambda c: abs(s_val - c[1])
                )

                sign_flip = (s_val * closest_val < 0) or (
                    sent_has_pos and not sent_has_neg and closest_val < 0 and s_val > 0
                )
                if sign_flip:
                    pg = _find_sentence_page(sent, pages_text)
                    text_loc = f"{sec_name}, p. {pg}" if pg else sec_name
                    key = ("direction_mismatch", sec_name, tbl_lbl, f"{s_raw}:{closest_raw}")
                    if key not in seen_alert_keys:
                        seen_alert_keys.add(key)
                        alerts.append(
                            TableTextAlert(
                                type="direction_mismatch",
                                severity="high",
                                detail=(
                                    f"Sign/direction mismatch for '{row_lbl}' ({closest_col}): "
                                    f"{text_loc} reports {s_raw}, whereas {tbl_lbl} shows {closest_raw}."
                                    if is_en
                                    else f"Cambio de signo/dirección para '{row_lbl}' ({closest_col}): "
                                    f"{text_loc} reporta {s_raw}, mientras {tbl_lbl} muestra {closest_raw}."
                                ),
                                text_location=text_loc,
                                table_location=f"{tbl_lbl} · {row_lbl} ({closest_col})",
                                reported_in_text=s_raw,
                                found_in_table=closest_raw,
                            )
                        )
                    continue

                if not narrowed and len(same_kind_cells) > 2:
                    continue

                diff = abs(s_val - closest_val)
                if s_is_pct:
                    if diff <= 0.2:
                        continue
                    sev = "high" if diff >= 5.0 else "medium"
                    alert_type: Literal["percentage_mismatch", "value_mismatch"] = "percentage_mismatch"
                else:
                    rel = diff / max(abs(closest_val), 1e-6)
                    if rel <= 0.02:
                        continue
                    sev = "high" if rel >= 0.15 else "medium"
                    alert_type = "value_mismatch"

                key = (alert_type, sec_name, tbl_lbl, f"{s_raw}:{closest_raw}")
                if key not in seen_alert_keys:
                    seen_alert_keys.add(key)
                    pg = _find_sentence_page(sent, pages_text)
                    text_loc = f"{sec_name}, p. {pg}" if pg else sec_name
                    alerts.append(
                        TableTextAlert(
                            type=alert_type,
                            severity=sev,
                            detail=(
                                f"Numeric discrepancy for '{row_lbl}' ({closest_col}): "
                                f"{text_loc} states {s_raw}, whereas {tbl_lbl} records {closest_raw}."
                                if is_en
                                else f"Discrepancia numérica para '{row_lbl}' ({closest_col}): "
                                f"{text_loc} afirma {s_raw}, pero {tbl_lbl} registra {closest_raw}."
                            ),
                            text_location=text_loc,
                            table_location=f"{tbl_lbl} · {row_lbl} ({closest_col})",
                            reported_in_text=s_raw,
                            found_in_table=closest_raw,
                        )
                    )

        clean = not any(a.severity in ("medium", "high") for a in alerts)
        audit = TableTextAudit(
            alerts=alerts[:20],
            checked_claims=checked_claims,
            clean=clean,
        )
        audit.summary = _build_table_text_summary(audit, language=language)
        return audit

    except Exception as exc:
        logger.warning("Unhandled exception in run_table_text_audit: %s", exc)
        return TableTextAudit(
            alerts=[
                TableTextAlert(
                    type="processing_error",
                    severity="low",
                    detail=f"Error no controlado en consistencia texto-tablas: {exc}",
                )
            ],
            checked_claims=0,
            clean=True,
            summary=f"Consistencia texto-tablas omitida por error: {exc}"[:300],
        )
