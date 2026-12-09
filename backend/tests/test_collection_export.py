"""Unit tests for POST /api/reviews/export-zip collection bundle generation."""

from __future__ import annotations

import asyncio
import io
import json
import zipfile

from app.domain.enums import ConfidenceLevel, RecommendationDecision, ReviewStatus
from app.domain.schemas import (
    EditorialRecommendation,
    PaperMetadata,
    ReviewDossier,
    ReviewResult,
)
from app.forensics import ForensicAudit
from app.routes import reviews as reviews_route


def test_export_zip_contains_summary_manifest_and_safe_dossiers(monkeypatch) -> None:
    sample_review = ReviewResult(
        review_id="rev_zip_01",
        status=ReviewStatus.COMPLETED,
        root_paper=PaperMetadata(
            paper_id="../../evil/paper_01",
            title="Clinical Biomarker Trial",
            year=2024,
        ),
        overall_fidelity_score=88.5,
        forensic_audit=ForensicAudit(
            sha256="a" * 64,
            supplementary_hashes={"data.csv": "b" * 64},
            alerts=[],
            clean=True,
            summary="Clean",
        ),
        dossier=ReviewDossier(
            summary="Short clinical summary.",
            main_claims=["Biomarker improves sensitivity."],
            recommendation=EditorialRecommendation(
                decision=RecommendationDecision.ACCEPT,
                confidence_level=ConfidenceLevel.HIGH,
                confidence_percent=91,
                justification="Well supported.",
            ),
        ),
    )

    async def _fake_load(_review_ids=None):
        return [sample_review]

    monkeypatch.setattr(reviews_route, "_load_completed_reviews", _fake_load)

    async def _run():
        resp = await reviews_route.export_collection_zip_endpoint(
            reviews_route.ExportZipRequest(review_ids=["rev_zip_01"], language="es")
        )
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode("utf-8"))
        return resp, b"".join(chunks)

    response, raw_zip = asyncio.run(_run())
    assert response.media_type == "application/zip"
    assert "scitrace_collection_bundle.zip" in response.headers.get("Content-Disposition", "")

    with zipfile.ZipFile(io.BytesIO(raw_zip), mode="r") as zf:
        names = zf.namelist()
        assert "collection_summary.md" in names
        assert "manifest_sha256.json" in names
        dossier_files = [n for n in names if n.startswith("dossiers/dossier_") and n.endswith(".md")]
        assert len(dossier_files) == 1

        for name in names:
            assert ".." not in name
            assert not name.startswith("/")

        manifest = json.loads(zf.read("manifest_sha256.json").decode("utf-8"))
        assert manifest["total_papers"] == 1
        assert manifest["papers"][0]["review_id"] == "rev_zip_01"
        assert manifest["papers"][0]["sha256"] == "a" * 64
        assert manifest["papers"][0]["recommendation"] == "Accept"
