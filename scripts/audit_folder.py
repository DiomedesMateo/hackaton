#!/usr/bin/env python3
"""Single-command headless CLI to audit any scientific paper folder (or collection) with SciTrace.

Usage examples:
    python scripts/audit_folder.py ./path/to/paper_folder --output ./out
    python scripts/audit_folder.py ./path/to/paper.pdf --output ./out --lang en
    python scripts/audit_folder.py ./path/to/collection_dir --output ./out --mode collection
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings  # noqa: E402
from app.domain.enums import ConfidenceLevel, RecommendationDecision, ReviewStatus, RubricVerdict  # noqa: E402
from app.domain.schemas import (  # noqa: E402
    DossierEvidenceCheck,
    EditorialRecommendation,
    EvidenceLocationCitation,
    PaperMetadata,
    ReviewResult,
)
from app.orchestration.event_bus import EventBus  # noqa: E402
from app.orchestration.pipeline import run_review_pipeline  # noqa: E402
from app.reporting.dossier_builder import build_collection_summary, build_review_dossier  # noqa: E402
from app.reporting.report_builder import build_json_report, build_markdown_report  # noqa: E402
from app.security_ingest import (  # noqa: E402
    ALLOWED_SUPPLEMENT_EXTENSIONS,
    MAX_PDF_BYTES,
    MAX_SUPPLEMENT_BYTES,
    is_sandbox_data_file,
    sanitize_filename,
)
from app.storage.database import Database  # noqa: E402

_IGNORED_DIRS = frozenset({".git", ".venv", "venv", "__pycache__", "node_modules", ".pytest_cache"})
_MAX_SUPPLEMENTS_PER_PAPER = 30
_SUPP_PDF_NAME_RE = re.compile(
    r"(?:^|[_\-\s.])(supp(?:lement(?:ary|al)?)?|appendix|additional[_\-\s]?file|"
    r"extended[_\-\s]?data|supporting[_\-\s]?info(?:rmation)?|si|datasheet|tables?|"
    r"protocol|methods?|figures?|checklist|readme|response|cover|letter|erratum|"
    r"corrigendum|rebuttal|review|codebook|questionnaire|survey|preregistration)(?:$|[_\-\s.\d])",
    re.IGNORECASE,
)


@dataclass
class PaperJob:
    slug: str
    pdf_path: Path
    supplement_paths: list[Path] = field(default_factory=list)
    supplementary_pdf_paths: list[Path] = field(default_factory=list)
    sandbox_data_paths: list[Path] = field(default_factory=list)
    skipped_files: list[str] = field(default_factory=list)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_supplementary_pdf(path: Path) -> bool:
    """Return True if a PDF's filename/folder strongly indicates supplementary material rather than main paper."""
    stem = path.stem
    parent_low = path.parent.name.lower()
    if parent_low in {"supplement", "supplements", "supplementary", "appendix", "si", "extras"}:
        return True
    return bool(_SUPP_PDF_NAME_RE.search(stem))


def _is_excluded_path(candidate: Path, root: Path, resolved_exclude: Optional[Path]) -> bool:
    rel_parts = candidate.relative_to(root).parts
    if any(part in _IGNORED_DIRS or part.startswith(".") for part in rel_parts):
        return True
    if resolved_exclude is not None:
        try:
            candidate.resolve().relative_to(resolved_exclude)
            return True
        except ValueError:
            pass
    return False


def _collect_supplements(
    folder: Path,
    exclude_dir: Optional[Path] = None,
) -> tuple[list[Path], list[str]]:
    """Recursively collect valid supplement files and record any skipped files transparently."""
    supplements: list[Path] = []
    skipped: list[str] = []
    resolved_exclude = exclude_dir.resolve() if exclude_dir else None

    for candidate in sorted(folder.rglob("*")):
        if not candidate.is_file():
            continue
        if _is_excluded_path(candidate, folder, resolved_exclude):
            continue
        ext = candidate.suffix.lower()
        if ext == ".pdf":
            continue
        rel_str = candidate.relative_to(folder).as_posix()
        if ext not in ALLOWED_SUPPLEMENT_EXTENSIONS:
            skipped.append(f"{rel_str} (unsupported extension '{ext or 'none'}')")
            continue
        try:
            size = candidate.stat().st_size
        except OSError:
            continue
        if size <= 0:
            skipped.append(f"{rel_str} (empty file)")
            continue
        if size > MAX_SUPPLEMENT_BYTES:
            skipped.append(f"{rel_str} (exceeds {MAX_SUPPLEMENT_BYTES // (1024 * 1024)} MB limit)")
            continue
        if len(supplements) >= _MAX_SUPPLEMENTS_PER_PAPER:
            skipped.append(f"{rel_str} (exceeded {_MAX_SUPPLEMENTS_PER_PAPER}-file supplement cap)")
            continue
        supplements.append(candidate)

    return supplements, skipped


def _collect_sandbox_data_files(
    folder: Path,
    exclude_dir: Optional[Path] = None,
) -> list[Path]:
    """Collect scientific binary/compressed data files (<= 25 MB) for read-only sandbox copying."""
    data_files: list[Path] = []
    resolved_exclude = exclude_dir.resolve() if exclude_dir else None

    for candidate in sorted(folder.rglob("*")):
        if not candidate.is_file():
            continue
        if _is_excluded_path(candidate, folder, resolved_exclude):
            continue
        if not is_sandbox_data_file(candidate):
            continue
        try:
            size = candidate.stat().st_size
        except OSError:
            continue
        if 0 < size <= MAX_SUPPLEMENT_BYTES and len(data_files) < _MAX_SUPPLEMENTS_PER_PAPER:
            data_files.append(candidate)

    return data_files


def _collect_valid_pdfs(folder: Path, exclude_dir: Optional[Path] = None) -> tuple[list[Path], list[str]]:
    """Collect valid PDFs under `folder` (excluding output/ignored dirs) and log oversized PDFs."""
    pdfs: list[Path] = []
    skipped: list[str] = []
    resolved_exclude = exclude_dir.resolve() if exclude_dir else None

    for candidate in sorted(folder.rglob("*.pdf")):
        if not candidate.is_file():
            continue
        if _is_excluded_path(candidate, folder, resolved_exclude):
            continue
        try:
            size = candidate.stat().st_size
        except OSError:
            continue
        if size <= 0:
            continue
        if size > MAX_PDF_BYTES:
            skipped.append(
                f"{candidate.relative_to(folder).as_posix()} (PDF exceeds {MAX_PDF_BYTES // (1024 * 1024)} MB limit)"
            )
            continue
        pdfs.append(candidate)

    return pdfs, skipped


def _pick_main_and_supp_pdfs(pdfs: list[Path], root: Path) -> tuple[Path, list[Path]]:
    """Choose the primary manuscript PDF from a list of PDFs belonging to ONE paper folder."""
    if len(pdfs) == 1:
        return pdfs[0], []

    primary_candidates = [p for p in pdfs if not _is_supplementary_pdf(p)]
    pool = primary_candidates if primary_candidates else pdfs
    pool_sorted = sorted(
        pool,
        key=lambda p: (len(p.relative_to(root).parts), -p.stat().st_size, p.name.lower()),
    )
    main_pdf = pool_sorted[0]
    supp_pdfs = [p for p in pdfs if p != main_pdf]
    return main_pdf, supp_pdfs


def _discover_jobs(
    target: Path,
    output_dir: Path,
    *,
    mode: str = "auto",
) -> list[PaperJob]:
    """Discover one or more (PDF, supplements, supp_pdfs) jobs from a file or folder path.

    Handles real-world scientific paper layouts cleanly:
    - Single PDF file
    - Single paper folder with 1 PDF + nested data/code subdirs (e.g. `paper/manuscript/main.pdf` + `paper/data/raw.csv`)
    - Single paper folder with main PDF + supplementary PDF (`paper.pdf` + `supplementary_info.pdf` + `code.py`)
    - Collection folder with multiple paper PDFs or multiple per-paper subfolders
    """
    resolved_target = target.resolve()
    resolved_out = output_dir.resolve()

    if resolved_target.is_file():
        if resolved_target.suffix.lower() != ".pdf":
            raise ValueError(f"Expected a .pdf file or folder, got: {resolved_target}")
        slug = sanitize_filename(resolved_target.stem, fallback="paper")
        return [PaperJob(slug=slug, pdf_path=resolved_target)]

    if not resolved_target.is_dir():
        raise FileNotFoundError(f"Input path does not exist: {resolved_target}")

    all_pdfs, skipped_pdfs = _collect_valid_pdfs(resolved_target, exclude_dir=resolved_out)
    if not all_pdfs:
        return []

    if mode == "single" or len(all_pdfs) == 1:
        main_pdf, supp_pdfs = _pick_main_and_supp_pdfs(all_pdfs, resolved_target)
        supps, skipped_supps = _collect_supplements(resolved_target, exclude_dir=resolved_out)
        sandbox_data = _collect_sandbox_data_files(resolved_target, exclude_dir=resolved_out)
        slug = sanitize_filename(resolved_target.name or main_pdf.stem, fallback="paper")
        return [
            PaperJob(
                slug=slug,
                pdf_path=main_pdf,
                supplement_paths=supps,
                supplementary_pdf_paths=supp_pdfs,
                sandbox_data_paths=sandbox_data,
                skipped_files=[*skipped_pdfs, *skipped_supps],
            )
        ]

    direct_pdfs = [p for p in all_pdfs if p.parent.resolve() == resolved_target]

    if mode == "auto":
        non_supp_pdfs = [p for p in all_pdfs if not _is_supplementary_pdf(p)]
        if len(non_supp_pdfs) == 1:
            main_pdf = non_supp_pdfs[0]
            supp_pdfs = [p for p in all_pdfs if p != main_pdf]
            supps, skipped_supps = _collect_supplements(resolved_target, exclude_dir=resolved_out)
            sandbox_data = _collect_sandbox_data_files(resolved_target, exclude_dir=resolved_out)
            slug = sanitize_filename(resolved_target.name or main_pdf.stem, fallback="paper")
            return [
                PaperJob(
                    slug=slug,
                    pdf_path=main_pdf,
                    supplement_paths=supps,
                    supplementary_pdf_paths=supp_pdfs,
                    sandbox_data_paths=sandbox_data,
                    skipped_files=[*skipped_pdfs, *skipped_supps],
                )
            ]

    if len(direct_pdfs) > 1:
        root_supps, root_skipped = _collect_supplements(resolved_target, exclude_dir=resolved_out)
        root_sandbox_data = _collect_sandbox_data_files(resolved_target, exclude_dir=resolved_out)
        pdf_stems = [p.stem.lower() for p in direct_pdfs]
        generic_supps = {
            s for s in root_supps if not any(stem and stem in s.stem.lower() for stem in pdf_stems)
        }
        generic_sandbox_data = {
            d for d in root_sandbox_data if not any(stem and stem in d.stem.lower() for stem in pdf_stems)
        }
        jobs: list[PaperJob] = []
        used_slugs: set[str] = set()
        for idx, pdf in enumerate(direct_pdfs, start=1):
            base_slug = sanitize_filename(pdf.stem, fallback=f"paper_{idx}")
            slug = base_slug if base_slug not in used_slugs else f"{base_slug}_{idx}"
            used_slugs.add(slug)
            matched_supps = [
                s for s in root_supps if (pdf.stem.lower() in s.stem.lower()) or (s in generic_supps)
            ]
            matched_sandbox_data = [
                d
                for d in root_sandbox_data
                if (pdf.stem.lower() in d.stem.lower()) or (d in generic_sandbox_data)
            ]
            jobs.append(
                PaperJob(
                    slug=slug,
                    pdf_path=pdf,
                    supplement_paths=matched_supps,
                    sandbox_data_paths=matched_sandbox_data,
                    skipped_files=root_skipped if idx == 1 else [],
                )
            )
        return jobs

    jobs = []
    used_slugs = set()
    for subdir in sorted(resolved_target.iterdir()):
        if not subdir.is_dir() or subdir.name in _IGNORED_DIRS or subdir.name.startswith("."):
            continue
        if subdir.resolve() == resolved_out:
            continue
        sub_pdfs, sub_skipped_pdfs = _collect_valid_pdfs(subdir, exclude_dir=resolved_out)
        if not sub_pdfs:
            continue
        sub_supps, sub_skipped_supps = _collect_supplements(subdir, exclude_dir=resolved_out)
        sub_sandbox_data = _collect_sandbox_data_files(subdir, exclude_dir=resolved_out)
        non_supp = [p for p in sub_pdfs if not _is_supplementary_pdf(p)]
        if len(non_supp) <= 1:
            main_pdf, supp_pdfs = _pick_main_and_supp_pdfs(sub_pdfs, subdir)
            base_slug = sanitize_filename(subdir.name, fallback=f"paper_{len(jobs) + 1}")
            slug = base_slug if base_slug not in used_slugs else f"{base_slug}_{len(jobs) + 1}"
            used_slugs.add(slug)
            jobs.append(
                PaperJob(
                    slug=slug,
                    pdf_path=main_pdf,
                    supplement_paths=sub_supps,
                    supplementary_pdf_paths=supp_pdfs,
                    sandbox_data_paths=sub_sandbox_data,
                    skipped_files=[*sub_skipped_pdfs, *sub_skipped_supps],
                )
            )
        else:
            for idx, pdf in enumerate(sub_pdfs, start=1):
                raw_slug = f"{subdir.name}_{pdf.stem}"
                base_slug = sanitize_filename(raw_slug, fallback=f"paper_{len(jobs) + 1}")
                slug = base_slug if base_slug not in used_slugs else f"{base_slug}_{idx}"
                used_slugs.add(slug)
                jobs.append(
                    PaperJob(
                        slug=slug,
                        pdf_path=pdf,
                        supplement_paths=sub_supps,
                        sandbox_data_paths=sub_sandbox_data,
                        skipped_files=[*sub_skipped_pdfs, *sub_skipped_supps] if idx == 1 else [],
                    )
                )

    return jobs


def _build_failed_fallback_result(
    *,
    review_id: str,
    job: PaperJob,
    error_msg: str,
    language: str,
    existing_result: Optional[ReviewResult] = None,
) -> ReviewResult:
    """Guarantee a valid minimal dossier.md + result.json marking Cannot be assessed on FAILED runs."""
    is_en = not (language or "en").lower().startswith("es")
    root_paper = (
        existing_result.root_paper
        if (existing_result is not None and existing_result.root_paper is not None)
        else PaperMetadata(
            paper_id=f"root_{review_id}",
            title=job.pdf_path.stem or job.pdf_path.name,
        )
    )
    fallback_result = (
        existing_result.model_copy(update={"root_paper": root_paper, "error": error_msg, "language": language})
        if existing_result is not None
        else ReviewResult(
            review_id=review_id,
            status=ReviewStatus.FAILED,
            root_paper=root_paper,
            language=language,
            error=error_msg,
        )
    )
    dossier = build_review_dossier(fallback_result, language=language)
    dossier.summary = (
        f'"{job.pdf_path.name}" could not be parsed or audited ({error_msg}). '
        "Claims are honestly marked as Cannot be assessed instead of guessing."
        if is_en
        else f'"{job.pdf_path.name}" no pudo parsearse ni auditarse ({error_msg}). '
        "Los hallazgos se marcan honestamente como Cannot be assessed sin especular."
    )
    dossier.main_claims = [
        (
            f"Unable to extract claims from '{job.pdf_path.name}' due to ingestion/parsing error."
            if is_en
            else f"No fue posible extraer hallazgos de '{job.pdf_path.name}' debido a un error de ingesta/parseo."
        )
    ]
    dossier.evidence_check = [
        DossierEvidenceCheck(
            claim_number=1,
            claim_id="claim_0",
            claim_text=dossier.main_claims[0],
            verdict=RubricVerdict.CANNOT_BE_ASSESSED,
            rationale=(
                f"Manuscript could not be audited ({error_msg}); marked Cannot be assessed."
                if is_en
                else f"El manuscrito no pudo auditarse ({error_msg}); marcado como Cannot be assessed."
            ),
            citations=[
                EvidenceLocationCitation(
                    paper_id=root_paper.paper_id,
                    section="Ingestion",
                    quote=None,
                )
            ],
        )
    ]
    dossier.reporting_gaps.missing_information.insert(
        0,
        (
            f"[{root_paper.paper_id}] Audit failed during ingestion/parsing ({error_msg}); "
            "manuscript claims Cannot be assessed."
            if is_en
            else f"[{root_paper.paper_id}] La auditoría falló durante la ingesta/parseo ({error_msg}); "
            "los hallazgos no pueden evaluarse (Cannot be assessed)."
        ),
    )
    dossier.questions_for_authors.insert(
        0,
        (
            f"Please provide a valid, unencrypted, readable PDF copy of '{job.pdf_path.name}' so its claims can be audited."
            if is_en
            else f"¿Pueden proporcionar una copia PDF válida, sin cifrar y legible de '{job.pdf_path.name}' para auditar sus hallazgos?"
        ),
    )
    dossier.recommendation = EditorialRecommendation(
        decision=RecommendationDecision.MINOR_REVISION,
        confidence_level=ConfidenceLevel.LOW,
        confidence_percent=10,
        justification=(
            f"Document could not be processed ({error_msg}); all claims remain Cannot be assessed."
            if is_en
            else f"El documento no pudo procesarse ({error_msg}); todos los hallazgos permanecen como Cannot be assessed."
        ),
    )
    fallback_result.dossier = dossier
    return fallback_result


async def _run_single_job(
    job: PaperJob,
    *,
    out_dir: Path,
    language: str,
    execute_code: bool,
    database: Database,
    quiet: bool = False,
) -> tuple[Optional[ReviewResult], float, Optional[str]]:
    """Run the full SciTrace audit pipeline on a single PaperJob and write dossier.md + result.json."""
    out_dir.mkdir(parents=True, exist_ok=True)
    review_id = f"cli_{uuid.uuid4().hex[:10]}"
    bus = EventBus()
    start_ts = time.perf_counter()

    if not quiet:
        supp_pdf_note = (
            f", {len(job.supplementary_pdf_paths)} supp PDF(s)" if job.supplementary_pdf_paths else ""
        )
        print(
            f"\n[SciTrace CLI] Auditing '{job.pdf_path.name}' "
            f"({len(job.supplement_paths)} supplement(s){supp_pdf_note}) -> {out_dir}"
        )

    async def _log_events() -> None:
        async for event in bus.subscribe(review_id):
            if not quiet:
                print(f"  [{event.progress:3d}%] {event.stage.value}: {event.message}", flush=True)
            if event.stage in (ReviewStatus.COMPLETED, ReviewStatus.FAILED):
                break

    listener = asyncio.create_task(_log_events())
    result: Optional[ReviewResult] = None
    caught_error: Optional[str] = None
    try:
        result = await run_review_pipeline(
            review_id=review_id,
            pdf_path=job.pdf_path,
            supplement_paths=job.supplement_paths or None,
            supplementary_pdf_paths=job.supplementary_pdf_paths or None,
            sandbox_data_paths=job.sandbox_data_paths or None,
            execute_code=execute_code,
            language=language,
            database=database,
            bus=bus,
        )
    except Exception as exc:
        caught_error = str(exc) or exc.__class__.__name__
    finally:
        try:
            await asyncio.wait_for(listener, timeout=2.0)
        except Exception:
            listener.cancel()

    elapsed = time.perf_counter() - start_ts

    if result is None or result.status == ReviewStatus.FAILED:
        err_msg = caught_error or (result.error if result and result.error else "Pipeline failed")
        (out_dir / "error.txt").write_text(err_msg + "\n", encoding="utf-8")
        fallback_result = _build_failed_fallback_result(
            review_id=review_id,
            job=job,
            error_msg=err_msg,
            language=language,
            existing_result=result,
        )
        md_report = build_markdown_report(fallback_result)
        json_report = build_json_report(fallback_result)
        json_report["cli_metadata"] = {
            "source_pdf": str(job.pdf_path),
            "supplements": [str(p) for p in job.supplement_paths],
            "supplementary_pdfs": [str(p) for p in job.supplementary_pdf_paths],
            "sandbox_data_files": [str(p) for p in job.sandbox_data_paths],
            "skipped_files": job.skipped_files,
            "elapsed_seconds": round(elapsed, 2),
            "language": language,
            "fallback_from_failure": True,
        }
        (out_dir / "dossier.md").write_text(md_report, encoding="utf-8")
        (out_dir / "result.json").write_text(
            json.dumps(json_report, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return fallback_result, elapsed, err_msg

    if job.skipped_files and result.dossier is not None:
        result.dossier.reporting_gaps.missing_information.append(
            f"[CLI ingest] {len(job.skipped_files)} file(s) skipped due to format/size limits: "
            + "; ".join(job.skipped_files[:8])
        )

    md_report = build_markdown_report(result)
    json_report = build_json_report(result)
    json_report["cli_metadata"] = {
        "source_pdf": str(job.pdf_path),
        "supplements": [str(p) for p in job.supplement_paths],
        "supplementary_pdfs": [str(p) for p in job.supplementary_pdf_paths],
        "sandbox_data_files": [str(p) for p in job.sandbox_data_paths],
        "skipped_files": job.skipped_files,
        "elapsed_seconds": round(elapsed, 2),
        "language": language,
    }

    (out_dir / "dossier.md").write_text(md_report, encoding="utf-8")
    (out_dir / "result.json").write_text(
        json.dumps(json_report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    return result, elapsed, result.error


async def _main_async(args: argparse.Namespace) -> int:
    if args.max_hops is not None:
        settings.max_hops = max(1, min(5, args.max_hops))
    if args.max_claims is not None:
        settings.max_claims = max(1, min(50, args.max_claims))

    target = Path(args.input_path)
    output_dir = Path(args.output).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    jobs = _discover_jobs(target, output_dir, mode=args.mode)
    if not jobs:
        print(f"[SciTrace CLI] No PDF files found in: {target}", file=sys.stderr)
        return 2

    db_path = Path(args.db).resolve() if args.db else (output_dir / "scitrace_cli.db")
    cli_db = Database(db_path=db_path)
    await cli_db.init_db()

    total_start = time.perf_counter()
    completed_results: list[ReviewResult] = []
    manifest_entries: list[dict[str, object]] = []
    had_failures = False

    multi_mode = len(jobs) > 1
    for job in jobs:
        job_out = (output_dir / job.slug) if multi_mode else output_dir
        result, elapsed, err = await _run_single_job(
            job,
            out_dir=job_out,
            language=args.lang,
            execute_code=(not args.no_exec),
            database=cli_db,
            quiet=args.quiet,
        )
        if result is not None and result.status == ReviewStatus.COMPLETED:
            completed_results.append(result)
            rec = result.dossier.recommendation.decision.value if result.dossier else "N/A"
            g_clean = result.grounding_audit.clean if result.grounding_audit else True
            rubric_counts = (
                Counter(ec.verdict.value for ec in result.dossier.evidence_check)
                if result.dossier
                else Counter()
            )
            usage_part = ""
            if result.usage is not None:
                cost_str = (
                    f", ~${result.usage.estimated_cost_usd:.5f}"
                    if result.usage.estimated_cost_usd is not None
                    else ""
                )
                usage_part = f" | Tokens: {result.usage.total_tokens:,} ({result.usage.llm_calls} calls{cost_str})"
            print(
                f"[OK] {job.pdf_path.name} | "
                f"Verified: {rubric_counts.get('Verified', 0)}, "
                f"Contradicted: {rubric_counts.get('Contradicted', 0)}, "
                f"Cannot be assessed: {rubric_counts.get('Cannot be assessed', 0)} | "
                f"Decision: {rec} | Grounding clean: {g_clean}{usage_part} | Time: {elapsed:.1f}s"
            )
            for fname in ("dossier.md", "result.json"):
                fpath = job_out / fname
                if fpath.is_file():
                    manifest_entries.append(
                        {
                            "file": str(fpath.relative_to(output_dir)),
                            "sha256": _sha256_file(fpath),
                        }
                    )
        else:
            had_failures = True
            for fname in ("dossier.md", "result.json", "error.txt"):
                fpath = job_out / fname
                if fpath.is_file():
                    manifest_entries.append(
                        {
                            "file": str(fpath.relative_to(output_dir)),
                            "sha256": _sha256_file(fpath),
                        }
                    )
            print(
                f"[FAIL] {job.pdf_path.name} | Time: {elapsed:.1f}s | Error: {err} (minimal Cannot-be-assessed dossier written)",
                file=sys.stderr,
            )

    if multi_mode and completed_results:
        summary_md = build_collection_summary(completed_results, language=args.lang).markdown
        summary_path = output_dir / "collection_summary.md"
        summary_path.write_text(summary_md, encoding="utf-8")
        manifest_entries.append(
            {
                "file": "collection_summary.md",
                "sha256": _sha256_file(summary_path),
            }
        )

    if manifest_entries:
        (output_dir / "manifest_sha256.json").write_text(
            json.dumps({"files": manifest_entries}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    total_elapsed = time.perf_counter() - total_start
    print(
        f"\n[SciTrace CLI] Finished {len(completed_results)}/{len(jobs)} paper(s) "
        f"in {total_elapsed:.1f}s -> {output_dir}"
    )
    return 0 if (completed_results and not had_failures) else 1


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run SciTrace peer-review audit headlessly on any paper folder or PDF."
    )
    parser.add_argument(
        "input_path",
        help="Path to a paper folder (PDF + optional data/code/supplements), a single PDF, or a collection directory.",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="./audit_output",
        help="Directory where dossier.md, result.json, and manifest_sha256.json will be written.",
    )
    parser.add_argument(
        "--mode",
        choices=("auto", "single", "collection"),
        default="auto",
        help="Input interpretation mode: auto-detect, single paper folder, or multi-paper collection (default: auto).",
    )
    parser.add_argument(
        "--lang",
        choices=("en", "es"),
        default="en",
        help="Output language for the audit report (default: en).",
    )
    parser.add_argument(
        "--max-hops",
        type=int,
        default=None,
        help="Override MAX_HOPS (1-5) for citation tracing.",
    )
    parser.add_argument(
        "--max-claims",
        type=int,
        default=None,
        help="Override MAX_CLAIMS (1-50) for claim extraction.",
    )
    parser.add_argument(
        "--no-exec",
        action="store_true",
        help="Disable sandboxed Python/R script re-execution (static analysis & dataset re-analysis still run).",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Optional SQLite DB path (defaults to <output>/scitrace_cli.db).",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress per-stage progress logs and only print the final summary.",
    )
    return parser


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()
    return asyncio.run(_main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
