"""Unit tests for file ingestion security hardening (magic bytes, limits, sanitization)."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.security_ingest import (
    MAX_PDF_BYTES,
    sanitize_filename,
    validate_pdf_bytes,
    validate_supplement_bytes,
)


def test_rejects_fake_pdf_without_magic_bytes() -> None:
    with pytest.raises(HTTPException) as exc_info:
        validate_pdf_bytes(b"THIS IS NOT A PDF FILE AT ALL", "fake.pdf")
    assert exc_info.value.status_code == 422


def test_rejects_forbidden_supplement_extensions() -> None:
    for bad_name in ("malware.exe", "drop.sh", "exploit.bat"):
        with pytest.raises(HTTPException) as exc_info:
            validate_supplement_bytes(b"echo hello", bad_name)
        assert exc_info.value.status_code == 400


def test_rejects_oversized_pdf() -> None:
    oversized = b"%PDF-1.7\n" + (b"0" * (MAX_PDF_BYTES + 1))
    with pytest.raises(HTTPException) as exc_info:
        validate_pdf_bytes(oversized, "huge.pdf")
    assert exc_info.value.status_code == 413


def test_sanitizes_path_traversal_filenames() -> None:
    cleaned = sanitize_filename("../../etc/passwd")
    assert ".." not in cleaned
    assert "/" not in cleaned
    assert "\\" not in cleaned
    assert cleaned == "passwd"

    cleaned_win = sanitize_filename(r"..\..\Windows\System32\cmd.exe")
    assert ".." not in cleaned_win
    assert "\\" not in cleaned_win
    assert cleaned_win == "cmd.exe"
