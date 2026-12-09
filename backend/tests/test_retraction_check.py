"""Unit tests for deterministic OpenAlex & Crossref retraction verification (mocked httpx)."""

from __future__ import annotations

import asyncio

import httpx

from app.retraction_check import run_retraction_audit


def test_detects_retracted_from_openalex() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if "api.openalex.org" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "id": "https://openalex.org/W123",
                    "doi": "https://doi.org/10.1000/retracted-oa",
                    "title": "Retracted Study OA",
                    "is_retracted": True,
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)

    async def _run():
        async with httpx.AsyncClient(transport=transport) as client:
            return await run_retraction_audit(
                "See previous work (10.1000/retracted-oa).",
                client=client,
                use_cache=False,
            )

    audit = asyncio.run(_run())
    assert audit.checked_dois == 1
    assert audit.retracted_count == 1
    assert audit.clean is False
    assert audit.records[0].status == "retracted"
    assert audit.records[0].source == "openalex"


def test_detects_retraction_from_crossref_update_to() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if "api.openalex.org" in str(request.url):
            return httpx.Response(
                200,
                json={"id": "W456", "title": "Study CR", "is_retracted": False},
            )
        if "api.crossref.org" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "message": {
                        "title": ["Study CR"],
                        "update-to": [
                            {
                                "type": "retraction",
                                "updated": {"date-parts": [[2023, 8, 14]]},
                            }
                        ],
                    }
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)

    async def _run():
        async with httpx.AsyncClient(transport=transport) as client:
            return await run_retraction_audit(
                "Reference DOI: 10.1000/retracted-cr.",
                client=client,
                use_cache=False,
            )

    audit = asyncio.run(_run())
    assert audit.checked_dois == 1
    assert audit.retracted_count == 1
    assert audit.clean is False
    assert audit.records[0].status == "retracted"
    assert audit.records[0].source == "crossref"
    assert audit.records[0].retraction_date == "2023-08-14"


def test_handles_network_timeout_as_unknown_without_raising() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Simulated timeout", request=request)

    transport = httpx.MockTransport(_handler)

    async def _run():
        async with httpx.AsyncClient(transport=transport) as client:
            return await run_retraction_audit(
                "Citation 10.1000/timeout-case.",
                client=client,
                use_cache=False,
            )

    audit = asyncio.run(_run())
    assert audit.checked_dois == 1
    assert audit.retracted_count == 0
    assert audit.clean is True
    assert audit.records[0].status == "unknown"
    assert audit.records[0].source == "none"
