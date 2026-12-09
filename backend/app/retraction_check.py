"""Deterministic retraction & expression-of-concern verifier against OpenAlex and Crossref.

Extracts up to 60 unique DOIs from the manuscript and bibliography, uses OpenAlex batch
queries (1-3 HTTP requests instead of 60) + persistent disk caching (`DocumentCache`) +
targeted Crossref fallback for unresolved/priority DOIs, and never fails the pipeline on
network timeouts or API errors.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Literal, Optional

import httpx
from pydantic import BaseModel, Field

from app.storage.document_cache import document_cache

logger = logging.getLogger(__name__)

_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)", re.IGNORECASE)
_MAX_DOIS_PER_PAPER = 60
_HTTP_TIMEOUT_SECONDS = 5.0
_CONCURRENCY_LIMIT = 8
_CROSSREF_PRIORITY_CAP = 8
_CACHE_NAMESPACE = "retraction"

_DOI_CACHE: dict[str, "RetractionRecord"] = {}


class RetractionRecord(BaseModel):
    """Single DOI retraction status retrieved from OpenAlex or Crossref."""

    doi: str
    status: Literal["retracted", "expression_of_concern", "clean", "unknown"]
    source: Literal["openalex", "crossref", "none"] = "none"
    title: Optional[str] = None
    retraction_date: Optional[str] = None
    detail: Optional[str] = None


class RetractionAudit(BaseModel):
    """Aggregated deterministic retraction audit for all extracted DOIs."""

    checked_dois: int = 0
    retracted_count: int = 0
    concern_count: int = 0
    records: list[RetractionRecord] = Field(default_factory=list)
    clean: bool = True
    summary: str = ""
    error: Optional[str] = None


def clean_doi_token(raw: str) -> str:
    """Normalize a raw DOI token by stripping trailing punctuation and unmatched brackets."""
    doi = raw.strip()
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi, flags=re.IGNORECASE)
    doi = re.sub(r"^doi:\s*", "", doi, flags=re.IGNORECASE)
    doi = doi.rstrip(".,;:!?]>'\"")
    while doi.endswith(")") and doi.count(")") > doi.count("("):
        doi = doi[:-1]
    return doi.strip()


def extract_dois_from_text(
    text: str,
    *,
    priority_doi: Optional[str] = None,
    max_dois: int = _MAX_DOIS_PER_PAPER,
) -> list[str]:
    """Extract up to `max_dois` unique DOIs, prioritizing `priority_doi` if supplied."""
    seen: set[str] = set()
    ordered: list[str] = []

    def _add(candidate: Optional[str]) -> None:
        if not candidate or len(ordered) >= max_dois:
            return
        cleaned = clean_doi_token(candidate)
        if not cleaned or "/" not in cleaned:
            return
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            ordered.append(cleaned)

    _add(priority_doi)
    for m in _DOI_RE.finditer(text or ""):
        _add(m.group(1))
        if len(ordered) >= max_dois:
            break

    return ordered


def _extract_crossref_date(update_entry: dict) -> Optional[str]:
    updated = update_entry.get("updated")
    if isinstance(updated, dict):
        parts = updated.get("date-parts")
        if isinstance(parts, list) and parts and isinstance(parts[0], list):
            return "-".join(str(p).zfill(2) for p in parts[0][:3])
    return None


def _get_cached_record(key: str) -> Optional[RetractionRecord]:
    if key in _DOI_CACHE:
        return _DOI_CACHE[key]
    disk = document_cache.get_json(_CACHE_NAMESPACE, key)
    if isinstance(disk, dict):
        try:
            rec = RetractionRecord.model_validate(disk)
            _DOI_CACHE[key] = rec
            return rec
        except Exception:
            return None
    return None


def _save_cached_record(key: str, rec: RetractionRecord) -> None:
    _DOI_CACHE[key] = rec
    try:
        document_cache.set_json(_CACHE_NAMESPACE, key, rec.model_dump(mode="json"))
    except Exception:
        pass


async def _batch_lookup_openalex(
    dois: list[str],
    client: httpx.AsyncClient,
) -> dict[str, dict]:
    """Resolve up to 60 DOIs in 1-3 batched OpenAlex queries instead of 60 sequential requests."""
    resolved: dict[str, dict] = {}
    batch_size = 25
    for start in range(0, len(dois), batch_size):
        chunk = dois[start : start + batch_size]
        filter_expr = "|".join(f"https://doi.org/{d}" for d in chunk)
        try:
            resp = await client.get(
                "https://api.openalex.org/works",
                params={
                    "filter": f"doi:{filter_expr}",
                    "select": "id,doi,title,is_retracted",
                    "per-page": len(chunk),
                },
                timeout=_HTTP_TIMEOUT_SECONDS + 2.0,
            )
            if resp.status_code != 200:
                continue
            results = (resp.json() or {}).get("results") or []
            for item in results:
                if not isinstance(item, dict):
                    continue
                raw_doi = item.get("doi")
                if raw_doi:
                    norm = clean_doi_token(str(raw_doi)).lower()
                    if norm:
                        resolved[norm] = item
        except Exception as exc:
            logger.debug("OpenAlex batch retraction lookup failed: %s", exc)
    return resolved


async def _check_crossref_doi(
    doi: str,
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    *,
    fallback_title: Optional[str] = None,
) -> Optional[RetractionRecord]:
    async with semaphore:
        try:
            cr_url = f"https://api.crossref.org/works/{doi}"
            resp = await client.get(cr_url, timeout=_HTTP_TIMEOUT_SECONDS)
            if resp.status_code != 200:
                return None
            msg = (resp.json() or {}).get("message") or {}
            titles = msg.get("title")
            cr_title = str(titles[0]) if isinstance(titles, list) and titles else fallback_title
            for field_name in ("update-to", "updated-by"):
                updates = msg.get(field_name) or []
                if isinstance(updates, list):
                    for upd in updates:
                        if not isinstance(upd, dict):
                            continue
                        u_type = str(upd.get("type") or "").strip().lower().replace("-", "_")
                        if u_type in {"retraction", "withdrawal"}:
                            return RetractionRecord(
                                doi=doi,
                                status="retracted",
                                source="crossref",
                                title=cr_title,
                                retraction_date=_extract_crossref_date(upd),
                                detail=f"Crossref `{u_type}` notice detected in `{field_name}`.",
                            )
                        if u_type == "expression_of_concern":
                            return RetractionRecord(
                                doi=doi,
                                status="expression_of_concern",
                                source="crossref",
                                title=cr_title,
                                retraction_date=_extract_crossref_date(upd),
                                detail=f"Crossref `expression_of_concern` notice detected in `{field_name}`.",
                            )

            relation = msg.get("relation") or {}
            if isinstance(relation, dict):
                retracted_by = relation.get("is-retracted-by") or []
                if isinstance(retracted_by, list) and retracted_by:
                    first_rel = retracted_by[0] if isinstance(retracted_by[0], dict) else {}
                    rel_id = str(first_rel.get("id") or "").strip()
                    return RetractionRecord(
                        doi=doi,
                        status="retracted",
                        source="crossref",
                        title=cr_title,
                        detail=(
                            f"Crossref `relation.is-retracted-by` links to retraction notice ({rel_id})."
                            if rel_id
                            else "Crossref `relation.is-retracted-by` retraction link detected."
                        ),
                    )
                concern_by = relation.get("is-expression-of-concern-by") or []
                if isinstance(concern_by, list) and concern_by:
                    return RetractionRecord(
                        doi=doi,
                        status="expression_of_concern",
                        source="crossref",
                        title=cr_title,
                        detail="Crossref `relation.is-expression-of-concern-by` link detected.",
                    )
            return RetractionRecord(
                doi=doi,
                status="clean",
                source="crossref",
                title=cr_title,
            )
        except Exception as exc:
            logger.debug("Crossref retraction lookup failed for %s: %s", doi, exc)
            return None


async def _check_single_doi(
    doi: str,
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    *,
    use_cache: bool = True,
    check_crossref_if_clean: bool = True,
) -> RetractionRecord:
    key = doi.lower()
    if use_cache:
        cached = _get_cached_record(key)
        if cached is not None:
            return cached

    async with semaphore:
        openalex_title: Optional[str] = None
        openalex_ok = False

        try:
            oa_url = f"https://api.openalex.org/works/https://doi.org/{doi}"
            resp = await client.get(
                oa_url,
                params={"select": "id,doi,title,is_retracted"},
                timeout=_HTTP_TIMEOUT_SECONDS,
            )
            if resp.status_code == 200:
                data = resp.json()
                openalex_ok = True
                openalex_title = data.get("title")
                if data.get("is_retracted") is True:
                    rec = RetractionRecord(
                        doi=doi,
                        status="retracted",
                        source="openalex",
                        title=openalex_title,
                        detail="Flagged as retracted (`is_retracted=True`) in OpenAlex.",
                    )
                    if use_cache:
                        _save_cached_record(key, rec)
                    return rec
        except Exception as exc:
            logger.debug("OpenAlex retraction lookup failed for %s: %s", doi, exc)

    if (not openalex_ok) or check_crossref_if_clean:
        cr_rec = await _check_crossref_doi(doi, client, semaphore, fallback_title=openalex_title)
        if cr_rec is not None:
            if use_cache:
                _save_cached_record(key, cr_rec)
            return cr_rec

    if openalex_ok:
        rec = RetractionRecord(
            doi=doi,
            status="clean",
            source="openalex",
            title=openalex_title,
        )
        if use_cache:
            _save_cached_record(key, rec)
        return rec

    return RetractionRecord(
        doi=doi,
        status="unknown",
        source="none",
        title=openalex_title,
        detail="Could not verify DOI (OpenAlex/Crossref timeout or network error).",
    )


def _build_retraction_summary(audit: RetractionAudit, *, language: str = "es") -> str:
    is_en = (language or "es").strip().lower().startswith("en")
    if audit.checked_dois == 0:
        return (
            "Retraction check: no DOIs detected in manuscript."
            if is_en
            else "Verificación de retractaciones: no se detectaron DOIs en el manuscrito."
        )

    flagged = [r for r in audit.records if r.status in {"retracted", "expression_of_concern"}]
    lines = [
        (
            f"Deterministic retraction check (OpenAlex/Crossref) — "
            f"{audit.checked_dois} DOI(s) checked | "
            f"{audit.retracted_count} retracted, {audit.concern_count} expressions of concern."
            if is_en
            else f"Verificación determinista de retractaciones (OpenAlex/Crossref) — "
            f"{audit.checked_dois} DOI(s) consultados | "
            f"{audit.retracted_count} retractados, {audit.concern_count} expresiones de preocupación."
        )
    ]
    for r in flagged[:6]:
        title_part = f" ({r.title[:80]})" if r.title else ""
        lines.append(f"- [{r.status.upper()} · {r.source}] DOI:{r.doi}{title_part}")
    return "\n".join(lines)[:900]


def build_llm_retraction_context(
    audit: Optional[RetractionAudit],
    *,
    language: str = "en",
) -> Optional[str]:
    """Return LLM context block ONLY when retracted or expression_of_concern DOIs are detected."""
    if audit is None or (audit.retracted_count == 0 and audit.concern_count == 0):
        return None
    is_en = (language or "en").strip().lower().startswith("en")
    if is_en:
        return (
            "=== DETERMINISTIC RETRACTION CHECK (OPENALEX / CROSSREF) ===\n"
            f"{audit.summary}\n"
            "MANDATORY INSTRUCTION: Record all retracted or expression-of-concern sources in "
            "`reporting_gaps.documented_problems` and mark claims relying on them as RETRACTED / Contradicted."
        )
    return (
        "=== VERIFICACIÓN DETERMINISTA DE RETRACTACIONES (OPENALEX / CROSSREF) ===\n"
        f"{audit.summary}\n"
        "INSTRUCCIÓN OBLIGATORIA: Incluye obligatoriamente las fuentes retractadas o con "
        "expresión de preocupación en `reporting_gaps.documented_problems` y marca cualquier "
        "afirmación apoyada en ellas como RETRACTED / alerta crítica."
    )


async def _run_lookup_with_client(
    dois: list[str],
    client: httpx.AsyncClient,
    *,
    use_cache: bool,
    use_batch_openalex: bool,
) -> list[RetractionRecord]:
    semaphore = asyncio.Semaphore(_CONCURRENCY_LIMIT)
    results_by_key: dict[str, RetractionRecord] = {}
    pending: list[str] = []

    for d in dois:
        k = d.lower()
        if use_cache:
            cached = _get_cached_record(k)
            if cached is not None:
                results_by_key[k] = cached
                continue
        pending.append(d)

    if pending and use_batch_openalex and len(pending) > 5:
        oa_batch = await _batch_lookup_openalex(pending, client)
        crossref_candidates: list[tuple[str, Optional[str], bool]] = []
        for idx, d in enumerate(pending):
            k = d.lower()
            item = oa_batch.get(k)
            if item is not None:
                title = item.get("title")
                if item.get("is_retracted") is True:
                    rec = RetractionRecord(
                        doi=d,
                        status="retracted",
                        source="openalex",
                        title=title,
                        detail="Flagged as retracted (`is_retracted=True`) in OpenAlex.",
                    )
                    if use_cache:
                        _save_cached_record(k, rec)
                    results_by_key[k] = rec
                elif idx < _CROSSREF_PRIORITY_CAP:
                    crossref_candidates.append((d, title, True))
                else:
                    rec = RetractionRecord(
                        doi=d,
                        status="clean",
                        source="openalex",
                        title=title,
                    )
                    if use_cache:
                        _save_cached_record(k, rec)
                    results_by_key[k] = rec
            else:
                crossref_candidates.append((d, None, False))

        async def _finish_cr(d: str, oa_title: Optional[str], oa_found: bool) -> RetractionRecord:
            cr_rec = await _check_crossref_doi(d, client, semaphore, fallback_title=oa_title)
            if cr_rec is not None:
                if use_cache:
                    _save_cached_record(d.lower(), cr_rec)
                return cr_rec
            if oa_found:
                rec = RetractionRecord(doi=d, status="clean", source="openalex", title=oa_title)
                if use_cache:
                    _save_cached_record(d.lower(), rec)
                return rec
            return RetractionRecord(
                doi=d,
                status="unknown",
                source="none",
                title=oa_title,
                detail="Could not verify DOI (OpenAlex/Crossref timeout or not found).",
            )

        if crossref_candidates:
            cr_done = await asyncio.gather(
                *(_finish_cr(d, t, ok) for d, t, ok in crossref_candidates[:20])
            )
            for rec in cr_done:
                results_by_key[rec.doi.lower()] = rec
            for d, t, ok in crossref_candidates[20:]:
                results_by_key[d.lower()] = RetractionRecord(
                    doi=d,
                    status="clean" if ok else "unknown",
                    source="openalex" if ok else "none",
                    title=t,
                )
    elif pending:
        done = await asyncio.gather(
            *(
                _check_single_doi(d, client, semaphore, use_cache=use_cache, check_crossref_if_clean=True)
                for d in pending
            )
        )
        for rec in done:
            results_by_key[rec.doi.lower()] = rec

    return [results_by_key[d.lower()] for d in dois if d.lower() in results_by_key]


async def run_retraction_audit(
    text: str,
    *,
    priority_doi: Optional[str] = None,
    client: Optional[httpx.AsyncClient] = None,
    use_cache: bool = True,
    language: str = "es",
) -> RetractionAudit:
    """Extract DOIs from text and verify retraction status asynchronously (fail-safe)."""
    is_en = (language or "es").strip().lower().startswith("en")
    try:
        dois = extract_dois_from_text(text, priority_doi=priority_doi, max_dois=_MAX_DOIS_PER_PAPER)
        if not dois:
            return RetractionAudit(
                checked_dois=0,
                retracted_count=0,
                concern_count=0,
                records=[],
                clean=True,
                summary=(
                    "Retraction check: no DOIs detected in manuscript."
                    if is_en
                    else "Verificación de retractaciones: no se detectaron DOIs en el manuscrito."
                ),
            )

        if client is not None:
            records = await _run_lookup_with_client(
                dois,
                client,
                use_cache=use_cache,
                use_batch_openalex=False,
            )
        else:
            headers = {"User-Agent": "SciTrace-Forensics/2.5 (mailto:audit@scitrace.local)"}
            async with httpx.AsyncClient(headers=headers, timeout=_HTTP_TIMEOUT_SECONDS) as owned_client:
                records = await _run_lookup_with_client(
                    dois,
                    owned_client,
                    use_cache=use_cache,
                    use_batch_openalex=True,
                )

        retracted_count = sum(1 for r in records if r.status == "retracted")
        concern_count = sum(1 for r in records if r.status == "expression_of_concern")
        clean = retracted_count == 0 and concern_count == 0

        audit = RetractionAudit(
            checked_dois=len(dois),
            retracted_count=retracted_count,
            concern_count=concern_count,
            records=records,
            clean=clean,
        )
        audit.summary = _build_retraction_summary(audit, language=language)
        return audit

    except Exception as exc:
        logger.warning("Unhandled exception in run_retraction_audit: %s", exc)
        return RetractionAudit(
            checked_dois=0,
            retracted_count=0,
            concern_count=0,
            records=[],
            clean=True,
            summary=(
                "Retraction check skipped due to transient network error."
                if is_en
                else "Verificación de retractaciones omitida por error transitorio de red."
            ),
            error=str(exc),
        )
