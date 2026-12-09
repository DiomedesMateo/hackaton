"""Deterministic file ingestion hardening: magic bytes, size/page limits, and filename sanitization.

Protects single-file uploads, batch uploads, and ZIP bundle generation against
spoofed extensions, oversized payloads, path traversal, and zip-slip attacks.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

import pymupdf as fitz
from fastapi import HTTPException

MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_PDF_PAGES = 500
MAX_SUPPLEMENT_BYTES = 25 * 1024 * 1024
MAX_BATCH_FILES = 10

ALLOWED_SUPPLEMENT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".csv",
        ".tsv",
        ".xlsx",
        ".json",
        ".py",
        ".r",
        ".rmd",
        ".qmd",
        ".ipynb",
        ".txt",
        ".md",
        ".m",
        ".jl",
        ".do",
        ".sql",
        ".yaml",
        ".yml",
        ".xml",
        ".tex",
        ".bib",
    }
)

SANDBOX_DATA_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".parquet",
        ".npy",
        ".npz",
        ".h5",
        ".hdf5",
        ".xls",
        ".rds",
        ".rda",
        ".rdata",
        ".dta",
        ".sav",
        ".mat",
    }
)
SANDBOX_COMPOUND_DATA_SUFFIXES: tuple[str, ...] = (".csv.gz", ".tsv.gz")


def is_sandbox_data_file(path: Path) -> bool:
    """Return True if `path` is a recognized scientific data file eligible for sandbox copying."""
    low_name = path.name.lower()
    if any(low_name.endswith(sfx) for sfx in SANDBOX_COMPOUND_DATA_SUFFIXES):
        return True
    return path.suffix.lower() in SANDBOX_DATA_EXTENSIONS

_SAFE_CHARS_RE = re.compile(r"[^A-Za-z0-9._-]+")
_ZIP_MAGIC = b"PK\x03\x04"


def sanitize_filename(raw_name: Optional[str], fallback: str = "document") -> str:
    """Sanitize a filename against path traversal, null bytes, and invalid characters (max 120 chars)."""
    if not raw_name or not raw_name.strip():
        return fallback

    normalized = raw_name.replace("\\", "/").replace("\x00", "")
    base = os.path.basename(normalized).strip()

    while ".." in base:
        base = base.replace("..", "_")

    base = base.replace("/", "_").replace("\\", "_")
    base = _SAFE_CHARS_RE.sub("_", base).strip("._-")

    if not base:
        return fallback

    if len(base) > 120:
        stem = Path(base).stem
        ext = Path(base).suffix[:16]
        base = f"{stem[: 120 - len(ext)]}{ext}"

    return base


def validate_pdf_bytes(
    content: bytes,
    filename: Optional[str] = None,
) -> tuple[str, int]:
    """Validate PDF size, %PDF- magic bytes (within first 1024 bytes), readability, and page count."""
    safe_name = sanitize_filename(filename, fallback="manuscript.pdf")

    if not content:
        raise HTTPException(
            status_code=400,
            detail=f"El archivo PDF '{safe_name}' está vacío.",
        )

    if len(content) > MAX_PDF_BYTES:
        mb = MAX_PDF_BYTES // (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail=f"El archivo PDF '{safe_name}' supera el límite máximo permitido de {mb} MB.",
        )

    if b"%PDF-" not in content[:1024]:
        raise HTTPException(
            status_code=422,
            detail=f"El archivo '{safe_name}' no tiene firma PDF válida (%PDF-).",
        )

    try:
        doc = fitz.open(stream=content, filetype="pdf")
    except Exception as exc:
        raise HTTPException(
            status_code=422,
            detail=f"El archivo '{safe_name}' está corrupto o no es un PDF legible: {exc}",
        ) from exc

    try:
        page_count = len(doc)
    finally:
        doc.close()

    if page_count <= 0:
        raise HTTPException(
            status_code=422,
            detail=f"El archivo PDF '{safe_name}' no contiene páginas.",
        )

    if page_count > MAX_PDF_PAGES:
        raise HTTPException(
            status_code=413,
            detail=(
                f"El archivo PDF '{safe_name}' tiene {page_count} páginas y excede el límite "
                f"máximo permitido de {MAX_PDF_PAGES} páginas."
            ),
        )

    return safe_name, page_count


def validate_supplement_bytes(
    content: bytes,
    filename: Optional[str],
) -> str:
    """Validate supplement extension whitelist, size limit, and magic/binary signature."""
    safe_name = sanitize_filename(filename, fallback="supplement.txt")
    ext = Path(safe_name).suffix.lower()

    if ext not in ALLOWED_SUPPLEMENT_EXTENSIONS:
        allowed_str = ", ".join(sorted(ALLOWED_SUPPLEMENT_EXTENSIONS))
        raise HTTPException(
            status_code=400,
            detail=f"Extensión '{ext or '(sin extensión)'}' no permitida en '{safe_name}'. Permitidas: {allowed_str}.",
        )

    if not content:
        raise HTTPException(
            status_code=400,
            detail=f"El archivo suplementario '{safe_name}' está vacío.",
        )

    if len(content) > MAX_SUPPLEMENT_BYTES:
        mb = MAX_SUPPLEMENT_BYTES // (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail=f"El archivo suplementario '{safe_name}' supera el límite máximo de {mb} MB.",
        )

    if ext == ".xlsx":
        if not content.startswith(_ZIP_MAGIC):
            raise HTTPException(
                status_code=422,
                detail=f"El archivo '{safe_name}' no tiene firma ZIP/XLSX válida (PK\\x03\\x04).",
            )
    else:
        if b"\x00" in content[:4096]:
            raise HTTPException(
                status_code=422,
                detail=f"El archivo de texto/código '{safe_name}' contiene bytes nulos binarios no válidos.",
            )

    return safe_name
