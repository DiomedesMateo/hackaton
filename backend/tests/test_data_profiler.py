"""Unit tests for deterministic CSV/TSV/XLSX dataset profiling."""

from __future__ import annotations

from pathlib import Path

from app.data_profiler import DatasetProfile, profile_datasets


def test_valid_csv_with_nulls_numeric_and_categorical(tmp_path: Path) -> None:
    csv_path = tmp_path / "cohort.csv"
    csv_path.write_text(
        "patient_id,age,group,response\n"
        "1,40,treatment,yes\n"
        "2,50,treatment,yes\n"
        "3,NA,control,no\n"
        "4,60,control,no\n"
        "5,50,treatment,yes\n",
        encoding="utf-8",
    )

    profiles = profile_datasets([csv_path])
    assert len(profiles) == 1
    prof = profiles[0]
    assert isinstance(prof, DatasetProfile)
    assert prof.error is None
    assert prof.row_count == 5
    assert prof.column_count == 4
    assert prof.truncated is False

    by_name = {c.name: c for c in prof.columns}
    assert by_name["age"].inferred_type == "numeric"
    assert by_name["age"].non_null_count == 4
    assert by_name["age"].missing_count == 1
    assert by_name["age"].mean == 50.0
    assert by_name["age"].min_val == 40.0
    assert by_name["age"].max_val == 60.0

    assert by_name["group"].inferred_type == "categorical"
    assert by_name["group"].top_values["treatment"] == 3
    assert by_name["group"].top_values["control"] == 2
    assert "N real = 5" in prof.summary


def test_malformed_or_empty_csv_handled_safely(tmp_path: Path) -> None:
    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_text("", encoding="utf-8")

    binary_csv = tmp_path / "corrupt.csv"
    binary_csv.write_bytes(b"\x00\xff\xfe\x80\x81")

    profiles = profile_datasets([empty_csv, binary_csv])
    assert len(profiles) == 2
    assert profiles[0].row_count == 0
    assert profiles[0].error is not None
    assert isinstance(profiles[1], DatasetProfile)
