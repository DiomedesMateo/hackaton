"""Safe static, numerical, and sandboxed re-analysis inspection of data, code, and supplements."""

from __future__ import annotations

import ast
import csv
import io
import json
import re
from pathlib import Path
from typing import Iterable, Optional

from app.analysis_runner import ReanalysisAudit, extract_notebook_code_with_cells
from app.data_profiler import DatasetProfile
from app.domain.schemas import (
    DataAndCodeCheck,
    DataCodeCheckItem,
    ExtractedClaim,
    SupplementArtifact,
)
from app.security_ingest import ALLOWED_SUPPLEMENT_EXTENSIONS

SUPPORTED_SUPPLEMENT_EXTS = set(ALLOWED_SUPPLEMENT_EXTENSIONS)

_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_SAMPLE_SIZE_RE = re.compile(r"\b[nN]\s*=\s*(\d[\d,]*)\b")
_TOTAL_N_CONTEXT_RE = re.compile(
    r"\b(?:total|overall|entire|full|complete|all)\s+(?:cohort|sample|dataset|patients?|participants?|subjects?|records?|rows?)\b"
    r"|\b(?:cohort|sample|dataset)\s+(?:of|with)\s+[nN]\s*=",
    re.IGNORECASE,
)


def _extract_claim_sample_sizes(claims: Iterable[ExtractedClaim]) -> list[tuple[str, int, bool]]:
    """Return list of (claim_id, claimed_n, is_explicit_total)."""
    out: list[tuple[str, int, bool]] = []
    seen: set[tuple[str, int]] = set()
    for c in claims:
        blob = f"{c.text} {c.source_span.quote}"
        is_total = bool(_TOTAL_N_CONTEXT_RE.search(blob))
        if c.metrics and c.metrics.sample_size:
            digits = re.findall(r"\d[\d,]*", c.metrics.sample_size)
            for d in digits:
                try:
                    n_val = int(d.replace(",", ""))
                    if (c.claim_id, n_val) not in seen:
                        seen.add((c.claim_id, n_val))
                        out.append((c.claim_id, n_val, is_total))
                except ValueError:
                    pass
        for m in _SAMPLE_SIZE_RE.finditer(blob):
            try:
                n_val = int(m.group(1).replace(",", ""))
                if (c.claim_id, n_val) not in seen:
                    seen.add((c.claim_id, n_val))
                    out.append((c.claim_id, n_val, is_total))
            except ValueError:
                pass
    return out


def _detect_csv_delimiter(sample: str, ext: str) -> str:
    if ext == ".tsv":
        return "\t"
    try:
        dialect = csv.Sniffer().sniff(sample[:4096], delimiters=",;\t")
        if dialect.delimiter in (",", ";", "\t"):
            return dialect.delimiter
    except Exception:
        pass
    counts = {d: sample[:4096].count(d) for d in (",", ";", "\t")}
    best = max(counts, key=lambda k: counts[k])
    return best if counts[best] > 0 else ","


def _check_sample_sizes_against_rows(
    *,
    filename: str,
    row_count: int,
    total_lines: int,
    claimed_ns: list[tuple[str, int, bool]],
    is_en: bool,
    verified: list[DataCodeCheckItem],
    failed: list[DataCodeCheckItem],
) -> None:
    """Compare claimed N values against row_count without false-flagging valid subgroups."""
    for cid, claimed_n, is_total in claimed_ns:
        if claimed_n == row_count:
            verified.append(
                DataCodeCheckItem(
                    item=f"Sample size N={claimed_n} ({cid})",
                    location=f"{filename}:2-{total_lines}",
                    details=(
                        f"Row count ({row_count}) matches reported N={claimed_n} in {cid}."
                        if is_en
                        else f"El número de filas ({row_count}) coincide con N={claimed_n} declarado en {cid}."
                    ),
                )
            )
        elif claimed_n > row_count and (claimed_n - row_count) > max(2, int(claimed_n * 0.05)):
            failed.append(
                DataCodeCheckItem(
                    item=f"Sample size mismatch N={claimed_n} > {row_count} rows ({cid})",
                    location=f"{filename}:2-{total_lines}",
                    details=(
                        f"Claim {cid} reports N={claimed_n}, exceeding the {row_count} data rows in {filename}."
                        if is_en
                        else f"El hallazgo {cid} declara N={claimed_n}, superando las {row_count} filas de {filename}."
                    ),
                )
            )
        elif is_total and claimed_n > 5 and abs(claimed_n - row_count) > max(2, int(claimed_n * 0.05)):
            failed.append(
                DataCodeCheckItem(
                    item=f"Total sample size mismatch N={claimed_n} vs {row_count} rows ({cid})",
                    location=f"{filename}:2-{total_lines}",
                    details=(
                        f"Claim {cid} reports total N={claimed_n}, but {filename} has {row_count} data rows."
                        if is_en
                        else f"El hallazgo {cid} declara un total de N={claimed_n}, pero {filename} contiene {row_count} filas."
                    ),
                )
            )


def _inspect_xlsx_supplement(
    path: Path,
    filename: str,
    claimed_ns: list[tuple[str, int, bool]],
    *,
    is_en: bool,
    artifacts: list[SupplementArtifact],
    verified: list[DataCodeCheckItem],
    failed: list[DataCodeCheckItem],
    could_not_be_run: list[DataCodeCheckItem],
) -> None:
    """Parse all sheets of an Excel workbook (.xlsx) safely via openpyxl (read-only, bounded rows)."""
    try:
        import openpyxl  # type: ignore[import-untyped]
    except Exception:
        artifacts.append(
            SupplementArtifact(
                filename=filename,
                file_type="xlsx",
                line_count=0,
                summary=(
                    "Excel workbook attached (openpyxl unavailable; export to CSV for row-level audit)."
                    if is_en
                    else "Libro Excel adjunto (openpyxl no disponible; exportar a CSV para auditoría fila a fila)."
                ),
            )
        )
        could_not_be_run.append(
            DataCodeCheckItem(
                item=filename,
                location=f"{filename}:sheet1",
                details=(
                    "Binary .xlsx parsing requires openpyxl; convert to .csv for automated numerical checks."
                    if is_en
                    else "El parseo binario .xlsx requiere openpyxl; convierte a .csv para verificación numérica automática."
                ),
            )
        )
        return

    wb = None
    try:
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        sheet_names = list(wb.sheetnames)[:6]
        if not sheet_names:
            failed.append(
                DataCodeCheckItem(
                    item=filename,
                    location=f"{filename}:sheet1",
                    details="Workbook has no sheets." if is_en else "El libro Excel no contiene hojas.",
                )
            )
            return

        total_rows_first = 0
        max_sheet_lines = 0
        first_headers: list[str] = []
        first_preview: list[str] = []
        sheet_summaries: list[str] = []

        for s_idx, sheet_name in enumerate(sheet_names):
            ws = wb[sheet_name]
            headers: list[str] = []
            row_count = 0
            preview: list[str] = []
            max_rows = 50_000

            for r_idx, raw_row in enumerate(ws.iter_rows(values_only=True), start=1):
                cells = ["" if v is None else str(v).strip() for v in raw_row]
                if not any(cells):
                    continue
                if not headers:
                    headers = [c or f"col_{i + 1}" for i, c in enumerate(cells)]
                    preview.append(f"L{r_idx}: {', '.join(headers[:8])[:140]}")
                    continue
                row_count += 1
                if len(preview) < 5:
                    preview.append(f"L{r_idx}: {', '.join(cells[:8])[:140]}")
                if row_count >= max_rows:
                    break

            total_lines = row_count + (1 if headers else 0)
            if total_lines > max_sheet_lines:
                max_sheet_lines = total_lines
            if s_idx == 0:
                total_rows_first = row_count
                first_headers = headers
                first_preview = preview
            sheet_summaries.append(f"'{sheet_name}' ({row_count} rows, {len(headers)} cols)")

            if row_count == 0 and s_idx == 0:
                failed.append(
                    DataCodeCheckItem(
                        item=filename,
                        location=f"{filename}:1",
                        details=(
                            "Excel sheet contains no data rows."
                            if is_en
                            else "La hoja Excel no contiene filas de datos."
                        ),
                    )
                )
                continue

            if row_count > 0:
                verified.append(
                    DataCodeCheckItem(
                        item=f"{filename}[{sheet_name}] ({row_count} rows, {len(headers)} cols)",
                        location=f"{filename}:1-{total_lines}",
                        details=(
                            f"Valid Excel sheet parsed ('{sheet_name}'); columns: {', '.join(headers[:8])}."
                            if is_en
                            else f"Hoja Excel válida ('{sheet_name}'); columnas detectadas: {', '.join(headers[:8])}."
                        ),
                    )
                )
                _check_sample_sizes_against_rows(
                    filename=filename,
                    row_count=row_count,
                    total_lines=total_lines,
                    claimed_ns=claimed_ns,
                    is_en=is_en,
                    verified=verified,
                    failed=failed,
                )

        artifacts.append(
            SupplementArtifact(
                filename=filename,
                file_type="xlsx",
                line_count=max_sheet_lines,
                summary=(
                    f"Excel workbook with {len(sheet_names)} sheet(s): {'; '.join(sheet_summaries)}."
                    if len(sheet_names) > 1
                    else (
                        f"Excel sheet '{sheet_names[0]}' with {total_rows_first} rows and {len(first_headers)} columns ({', '.join(first_headers[:6])})."
                        if is_en
                        else f"Hoja Excel '{sheet_names[0]}' con {total_rows_first} filas y {len(first_headers)} columnas ({', '.join(first_headers[:6])})."
                    )
                ),
                preview_lines=first_preview,
            )
        )
    except Exception as exc:
        failed.append(
            DataCodeCheckItem(
                item=filename,
                location=filename,
                details=f"Excel read error: {exc}" if is_en else f"Error leyendo Excel: {exc}",
            )
        )
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass


def analyze_supplements(
    supplement_paths: list[Path],
    claims: list[ExtractedClaim],
    *,
    language: str = "en",
    reanalysis_audit: Optional[ReanalysisAudit] = None,
    dataset_profiles: Optional[list[DatasetProfile]] = None,
) -> tuple[list[SupplementArtifact], DataAndCodeCheck]:
    """Inspect uploaded data/code/supplement files and merge sandboxed re-analysis results."""
    is_en = (language or "en").lower().startswith("en")
    artifacts: list[SupplementArtifact] = []
    verified: list[DataCodeCheckItem] = []
    failed: list[DataCodeCheckItem] = []
    could_not_be_run: list[DataCodeCheckItem] = []

    if not supplement_paths:
        summary = (
            "No external data tables or code files were supplied with this submission."
            if is_en
            else "No se adjuntaron tablas de datos ni archivos de código con este manuscrito."
        )
        could_not_be_run.append(
            DataCodeCheckItem(
                item="Data & code reproduction" if is_en else "Reproducción de datos y código",
                location=None,
                details=summary,
            )
        )
        return artifacts, DataAndCodeCheck(
            verified=verified,
            failed=failed,
            could_not_be_run=could_not_be_run,
            summary=summary,
        )

    claimed_ns = _extract_claim_sample_sizes(claims)
    exec_by_file = {
        ex.filename: ex for ex in (reanalysis_audit.executions if reanalysis_audit else [])
    }

    for path in supplement_paths:
        filename = path.name
        ext = path.suffix.lower()
        if not path.is_file():
            could_not_be_run.append(
                DataCodeCheckItem(
                    item=filename,
                    location=filename,
                    details="File missing on disk." if is_en else "Archivo no encontrado en disco.",
                )
            )
            continue

        if ext == ".xlsx":
            _inspect_xlsx_supplement(
                path,
                filename,
                claimed_ns,
                is_en=is_en,
                artifacts=artifacts,
                verified=verified,
                failed=failed,
                could_not_be_run=could_not_be_run,
            )
            continue

        try:
            raw_text = path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            failed.append(
                DataCodeCheckItem(
                    item=filename,
                    location=filename,
                    details=f"Read error: {exc}" if is_en else f"Error de lectura: {exc}",
                )
            )
            continue

        lines = raw_text.splitlines()
        preview = [f"L{idx + 1}: {line[:140]}" for idx, line in enumerate(lines[:5])]

        if ext in {".csv", ".tsv"}:
            delimiter = _detect_csv_delimiter(raw_text, ext)
            reader = list(csv.reader(io.StringIO(raw_text), delimiter=delimiter))
            headers = reader[0] if reader else []
            data_rows = [r for r in reader[1:] if any(cell.strip() for cell in r)]
            row_count = len(data_rows)

            artifacts.append(
                SupplementArtifact(
                    filename=filename,
                    file_type=ext.lstrip("."),
                    line_count=len(lines),
                    summary=(
                        f"Tabular dataset with {row_count} rows and {len(headers)} columns ({', '.join(headers[:6])})."
                        if is_en
                        else f"Dataset tabular con {row_count} filas y {len(headers)} columnas ({', '.join(headers[:6])})."
                    ),
                    preview_lines=preview,
                )
            )

            if row_count == 0:
                failed.append(
                    DataCodeCheckItem(
                        item=filename,
                        location=f"{filename}:1",
                        details=(
                            "Data table contains no data rows."
                            if is_en
                            else "La tabla de datos no contiene filas de registros."
                        ),
                    )
                )
            else:
                verified.append(
                    DataCodeCheckItem(
                        item=f"{filename} ({row_count} rows, {len(headers)} cols)",
                        location=f"{filename}:1-{len(lines)}",
                        details=(
                            f"Valid tabular structure parsed cleanly; header columns: {', '.join(headers[:8])}."
                            if is_en
                            else f"Estructura tabular válida; columnas detectadas: {', '.join(headers[:8])}."
                        ),
                    )
                )
                _check_sample_sizes_against_rows(
                    filename=filename,
                    row_count=row_count,
                    total_lines=len(lines),
                    claimed_ns=claimed_ns,
                    is_en=is_en,
                    verified=verified,
                    failed=failed,
                )

        elif ext == ".json":
            try:
                parsed_json = json.loads(raw_text)
                kind = type(parsed_json).__name__
                size_info = len(parsed_json) if isinstance(parsed_json, (list, dict)) else 1
                artifacts.append(
                    SupplementArtifact(
                        filename=filename,
                        file_type="json",
                        line_count=len(lines),
                        summary=(
                            f"Valid JSON ({kind}, {size_info} top-level entries)."
                            if is_en
                            else f"JSON válido ({kind}, {size_info} entradas principales)."
                        ),
                        preview_lines=preview,
                    )
                )
                verified.append(
                    DataCodeCheckItem(
                        item=f"{filename} (JSON schema)",
                        location=f"{filename}:1-{len(lines)}",
                        details=(
                            f"Parsed valid JSON ({kind}, {size_info} entries)."
                            if is_en
                            else f"JSON válido parseado ({kind}, {size_info} entradas)."
                        ),
                    )
                )
            except json.JSONDecodeError as exc:
                artifacts.append(
                    SupplementArtifact(
                        filename=filename,
                        file_type="json",
                        line_count=len(lines),
                        summary=f"Invalid JSON at line {exc.lineno}.",
                        preview_lines=preview,
                    )
                )
                failed.append(
                    DataCodeCheckItem(
                        item=f"{filename} (JSON parse)",
                        location=f"{filename}:{exc.lineno}",
                        details=f"JSON syntax error: {exc.msg}",
                    )
                )

        elif ext == ".py":
            ex = exec_by_file.get(filename)
            artifacts.append(
                SupplementArtifact(
                    filename=filename,
                    file_type="py",
                    line_count=len(lines),
                    summary=(
                        f"Python script ({len(lines)} lines)"
                        + (f" — sandbox {ex.status} ({ex.elapsed_seconds}s)." if ex else " inspected statically via AST.")
                    ),
                    preview_lines=preview,
                )
            )
            try:
                tree = ast.parse(raw_text, filename=filename)
                func_names = [
                    node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                ]
                verified.append(
                    DataCodeCheckItem(
                        item=f"{filename} (Python AST)",
                        location=f"{filename}:1-{len(lines)}",
                        details=(
                            f"Valid Python syntax ({len(func_names)} functions: {', '.join(func_names[:6]) or 'script-level'})."
                            if is_en
                            else f"Sintaxis Python válida ({len(func_names)} funciones: {', '.join(func_names[:6]) or 'nivel script'})."
                        ),
                    )
                )
                if ex is not None:
                    if ex.status == "executed":
                        out_snippet = " ".join(ex.stdout.split())[:220] or "(no stdout)"
                        verified.append(
                            DataCodeCheckItem(
                                item=f"{filename} (sandbox execution)",
                                location=f"{filename}:1-{len(lines)}",
                                details=(
                                    f"Executed cleanly in isolated sandbox in {ex.elapsed_seconds}s. Output: {out_snippet}"
                                    if is_en
                                    else f"Ejecutado correctamente en sandbox aislado en {ex.elapsed_seconds}s. Salida: {out_snippet}"
                                ),
                            )
                        )
                    elif ex.status == "failed":
                        err_snippet = " ".join((ex.stderr or ex.reason or "execution error").split())[:240]
                        failed.append(
                            DataCodeCheckItem(
                                item=f"{filename} (sandbox execution failed)",
                                location=f"{filename}:1",
                                details=f"Script failed in sandbox ({ex.reason}): {err_snippet}",
                            )
                        )
                    else:
                        could_not_be_run.append(
                            DataCodeCheckItem(
                                item=f"{filename} (sandbox {ex.status})",
                                location=f"{filename}:1",
                                details=ex.reason or "Execution skipped/blocked by sandbox policy.",
                            )
                        )
                else:
                    could_not_be_run.append(
                        DataCodeCheckItem(
                            item=f"{filename} (runtime execution)",
                            location=f"{filename}:1",
                            details=(
                                "Static AST & line-indexed inspection completed (runtime execution not requested)."
                                if is_en
                                else "Inspección estática AST por línea completada (ejecución no solicitada)."
                            ),
                        )
                    )
            except SyntaxError as exc:
                failed.append(
                    DataCodeCheckItem(
                        item=f"{filename} (Python syntax)",
                        location=f"{filename}:{exc.lineno or 1}",
                        details=f"SyntaxError: {exc.msg}",
                    )
                )

        elif ext == ".ipynb":
            ex = exec_by_file.get(filename)
            try:
                nb = json.loads(raw_text)
                cells = nb.get("cells", []) if isinstance(nb, dict) else []
                code_cells = [c for c in cells if isinstance(c, dict) and c.get("cell_type") == "code"]
                py_src, _extracted_count = extract_notebook_code_with_cells(path)
                extracted_lines = py_src.splitlines() if py_src.strip() else []
                aligned_line_count = len(extracted_lines) if extracted_lines else len(lines)
                nb_preview = (
                    [f"L{idx + 1}: {line[:140]}" for idx, line in enumerate(extracted_lines[:5])]
                    if extracted_lines
                    else preview
                )
                artifacts.append(
                    SupplementArtifact(
                        filename=filename,
                        file_type="ipynb",
                        line_count=aligned_line_count,
                        summary=(
                            f"Jupyter notebook with {len(cells)} cells ({len(code_cells)} code cells, {aligned_line_count} extracted code lines)"
                            + (f" — sandbox {ex.status}." if ex else ".")
                        ),
                        preview_lines=nb_preview,
                    )
                )
                verified.append(
                    DataCodeCheckItem(
                        item=f"{filename} ({len(code_cells)} code cells)",
                        location=f"{filename}:1",
                        details=(
                            f"Valid notebook JSON structure with {len(code_cells)} code cells."
                            if is_en
                            else f"Estructura JSON válida con {len(code_cells)} celdas de código."
                        ),
                    )
                )
                if ex is not None:
                    if ex.status == "executed":
                        out_snippet = " ".join(ex.stdout.split())[:220] or "(no stdout)"
                        verified.append(
                            DataCodeCheckItem(
                                item=f"{filename} (notebook sandbox execution)",
                                location=f"{filename}:1",
                                details=f"Notebook code cells executed cleanly in sandbox ({ex.elapsed_seconds}s). Output: {out_snippet}",
                            )
                        )
                    elif ex.status == "failed":
                        err_snippet = " ".join((ex.stderr or ex.reason or "execution error").split())[:240]
                        failed.append(
                            DataCodeCheckItem(
                                item=f"{filename} (notebook execution failed)",
                                location=f"{filename}:1",
                                details=f"Notebook execution failed in sandbox ({ex.reason}): {err_snippet}",
                            )
                        )
                    else:
                        could_not_be_run.append(
                            DataCodeCheckItem(
                                item=f"{filename} (notebook {ex.status})",
                                location=f"{filename}:1",
                                details=ex.reason or "Notebook execution blocked/skipped by sandbox policy.",
                            )
                        )
                else:
                    could_not_be_run.append(
                        DataCodeCheckItem(
                            item=f"{filename} (notebook execution)",
                            location=f"{filename}:1",
                            details=(
                                "Static cell inspection completed (kernel execution not requested)."
                                if is_en
                                else "Inspección estática de celdas completada."
                            ),
                        )
                    )
            except Exception as exc:
                failed.append(
                    DataCodeCheckItem(
                        item=filename,
                        location=f"{filename}:1",
                        details=f"Invalid notebook format: {exc}",
                    )
                )

        else:
            ex = exec_by_file.get(filename)
            nums_found = len(_NUMBER_RE.findall(raw_text))
            artifacts.append(
                SupplementArtifact(
                    filename=filename,
                    file_type=ext.lstrip(".") or "txt",
                    line_count=len(lines),
                    summary=(
                        f"Supplemental {ext.lstrip('.').upper()} file ({len(lines)} lines, {nums_found} numeric tokens)."
                        if is_en
                        else f"Archivo suplementario {ext.lstrip('.').upper()} ({len(lines)} líneas, {nums_found} valores numéricos)."
                    ),
                    preview_lines=preview,
                )
            )
            verified.append(
                DataCodeCheckItem(
                    item=f"{filename} ({len(lines)} lines)",
                    location=f"{filename}:1-{len(lines)}",
                    details=(
                        "File parsed and indexed with line numbers for traceability."
                        if is_en
                        else "Archivo leído e indexado con números de línea para trazabilidad."
                    ),
                )
            )
            if ext == ".r":
                if ex is not None and ex.status == "executed":
                    out_snippet = " ".join(ex.stdout.split())[:220] or "(no stdout)"
                    verified.append(
                        DataCodeCheckItem(
                            item=f"{filename} (Rscript sandbox execution)",
                            location=f"{filename}:1-{len(lines)}",
                            details=f"R script executed cleanly in sandbox ({ex.elapsed_seconds}s). Output: {out_snippet}",
                        )
                    )
                elif ex is not None and ex.status == "failed":
                    err_snippet = " ".join((ex.stderr or ex.reason or "R error").split())[:240]
                    failed.append(
                        DataCodeCheckItem(
                            item=f"{filename} (Rscript execution failed)",
                            location=f"{filename}:1",
                            details=f"R script failed in sandbox ({ex.reason}): {err_snippet}",
                        )
                    )
                else:
                    could_not_be_run.append(
                        DataCodeCheckItem(
                            item=f"{filename} (R execution)",
                            location=f"{filename}:1",
                            details=(
                                (ex.reason if ex and ex.reason else None)
                                or (
                                    "R runtime is not executed in sandbox; static line-indexed review performed."
                                    if is_en
                                    else "El entorno R no se ejecuta en sandbox; se realizó revisión estática por línea."
                                )
                            ),
                        )
                    )

    for dp in dataset_profiles or []:
        for gc in dp.group_comparisons[:6]:
            verified.append(
                DataCodeCheckItem(
                    item=f"Recomputed group test ({dp.filename})",
                    location=dp.filename,
                    details=gc,
                )
            )
        for ct in dp.contingency_tests[:4]:
            verified.append(
                DataCodeCheckItem(
                    item=f"Recomputed contingency test ({dp.filename})",
                    location=dp.filename,
                    details=ct,
                )
            )
        for corr in dp.correlations[:4]:
            verified.append(
                DataCodeCheckItem(
                    item=f"Recomputed correlation ({dp.filename})",
                    location=dp.filename,
                    details=corr,
                )
            )
        for qf in dp.quality_flags[:4]:
            if "leakage" in qf.lower() or "duplicate" in qf.lower():
                failed.append(
                    DataCodeCheckItem(
                        item=f"Dataset quality alert ({dp.filename})",
                        location=dp.filename,
                        details=qf,
                    )
                )

    if reanalysis_audit:
        for cf in reanalysis_audit.code_findings:
            if cf.severity in ("medium", "high") and cf.category != "dangerous_operation":
                failed.append(
                    DataCodeCheckItem(
                        item=f"Code audit ({cf.category})",
                        location=cf.location,
                        details=cf.detail,
                    )
                )

    summary = (
        f"Inspected {len(artifacts)} supplemental file(s): {len(verified)} verified, {len(failed)} failed, {len(could_not_be_run)} could not be run."
        if is_en
        else f"Se inspeccionaron {len(artifacts)} archivo(s) suplementario(s): {len(verified)} verificados, {len(failed)} fallidos, {len(could_not_be_run)} no ejecutables."
    )

    return artifacts, DataAndCodeCheck(
        verified=verified,
        failed=failed,
        could_not_be_run=could_not_be_run,
        summary=summary,
    )
