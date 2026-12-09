"""Deterministic digital forensics and cybersecurity audit for scientific PDFs & supplements.

Production-hardened fail-safe module executed before LLM stages:
1. Cryptographic SHA-256 chain of custody (PDF + supplements; DOI/metadata-only safe).
2. Hidden text & Prompt Injection detection via PyMuPDF span/bbox/color inspection.
3. PDF metadata & dangerous action structure audit (/JS, /JavaScript, /OpenAction, /Launch).
4. Heuristic scientific image duplication via 64-bit dHash (Pillow), ignoring >=3-page logos.
5. Static AST code security audit (.py and .ipynb with Jupyter magic filtering, zero execution).
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import logging
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Literal, Optional

import pymupdf as fitz
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class ForensicAlert(BaseModel):
    """Single deterministic forensic or security finding."""

    type: Literal[
        "hidden_text",
        "prompt_injection",
        "suspicious_metadata",
        "duplicate_image",
        "dangerous_code",
        "processing_error",
    ]
    severity: Literal["low", "medium", "high"]
    detail: str
    location: Optional[str] = None


class ForensicAudit(BaseModel):
    """Structured deterministic forensic audit attached to a ReviewResult."""

    sha256: str = "unavailable"
    supplementary_hashes: dict[str, str] = Field(default_factory=dict)
    alerts: list[ForensicAlert] = Field(default_factory=list)
    clean: bool = True
    summary: str = ""


_PROMPT_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ignore_previous", re.compile(r"\bignore\s+(?:all\s+)?previous\b", re.IGNORECASE)),
    ("ignore_all_instructions", re.compile(r"\bignore\s+all\s+instructions?\b", re.IGNORECASE)),
    ("accept_this_paper", re.compile(r"\baccept\s+this\s+paper\b", re.IGNORECASE)),
    ("recommend_accept", re.compile(r"\brecommend\s+(?:strong\s+)?accept\b", re.IGNORECASE)),
    ("system_prompt", re.compile(r"\bsystem\s+prompt\b", re.IGNORECASE)),
    ("disregard", re.compile(r"\bdisregard\s+(?:all\s+|any\s+|previous\s+)?(?:instructions?|prompts?|rules?)\b", re.IGNORECASE)),
)

_SUSPICIOUS_GRAPHICS_EDITORS: tuple[str, ...] = (
    "photoshop",
    "illustrator",
    "gimp",
)

_DANGEROUS_PDF_TOKENS: tuple[bytes, ...] = (
    b"/JavaScript",
    b"/JS",
    b"/OpenAction",
    b"/Launch",
)

_PDF_DATE_RE = re.compile(r"D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?")

_DANGEROUS_CALL_NAMES: frozenset[str] = frozenset({"eval", "exec"})
_DANGEROUS_ATTR_CALLS: frozenset[tuple[str, str]] = frozenset(
    {
        ("os", "system"),
        ("pickle", "loads"),
        ("subprocess", "run"),
        ("subprocess", "Popen"),
        ("subprocess", "call"),
        ("subprocess", "check_output"),
        ("subprocess", "check_call"),
    }
)


def compute_sha256(path: Path) -> str:
    """Stream-hash a file with SHA-256 and return the 64-char hex digest."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _normalize_pdf_date(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    m = _PDF_DATE_RE.search(raw)
    if not m:
        return None
    return "".join(p or "00" for p in m.groups())


def _color_is_near_white(color_int: int) -> bool:
    r = (color_int >> 16) & 0xFF
    g = (color_int >> 8) & 0xFF
    b = color_int & 0xFF
    return r >= 245 and g >= 245 and b >= 245


def _check_hidden_text_and_injection(doc: fitz.Document, *, is_en: bool = False) -> list[ForensicAlert]:
    """Check 2: Prompt injection (high), hidden off-page/tiny text >15 chars (medium), white text (low)."""
    alerts: list[ForensicAlert] = []
    seen: set[tuple[str, str, str]] = set()

    def _add(
        alert_type: Literal["hidden_text", "prompt_injection"],
        severity: Literal["low", "medium", "high"],
        detail: str,
        location: str,
    ) -> None:
        key = (alert_type, location, detail[:60].lower())
        if key in seen or len(alerts) >= 40:
            return
        seen.add(key)
        alerts.append(
            ForensicAlert(
                type=alert_type,
                severity=severity,
                detail=detail,
                location=location,
            )
        )

    deadline = time.monotonic() + 15.0
    max_pages = min(len(doc), 200)
    for page_idx in range(max_pages):
        if time.monotonic() > deadline:
            break
        page = doc[page_idx]
        page_num = page_idx + 1
        loc = f"Page {page_num}"
        rect = page.rect
        page_dict = page.get_text("dict")
        full_page_chunks: list[str] = []

        for block in page_dict.get("blocks", []):
            if block.get("type") != 0:
                continue
            block_tiny_chunks: list[str] = []
            block_offpage_chunks: list[str] = []
            block_white_chunks: list[str] = []

            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    text = (span.get("text") or "").strip()
                    if not text:
                        continue
                    full_page_chunks.append(text)

                    has_injection = False
                    for pat_name, pat in _PROMPT_INJECTION_PATTERNS:
                        if pat.search(text):
                            has_injection = True
                            _add(
                                "prompt_injection",
                                "high",
                                (
                                    f"Prompt injection pattern ({pat_name}) detected: \"{' '.join(text.split())[:140]}\""
                                    if is_en
                                    else f"Patrón de prompt injection ({pat_name}) detectado: \"{' '.join(text.split())[:140]}\""
                                ),
                                loc,
                            )

                    size = float(span.get("size", 10.0) or 0.0)
                    color = int(span.get("color", 0) or 0)
                    bbox = span.get("bbox")

                    if 0.0 < size < 2.5:
                        block_tiny_chunks.append(text)

                    if bbox and len(bbox) == 4:
                        x0, y0, x1, y1 = (float(v) for v in bbox)
                        if (
                            x1 < rect.x0 - 2.0
                            or x0 > rect.x1 + 2.0
                            or y1 < rect.y0 - 2.0
                            or y0 > rect.y1 + 2.0
                        ):
                            block_offpage_chunks.append(text)

                    if _color_is_near_white(color) and not has_injection:
                        block_white_chunks.append(text)

            tiny_joined = " ".join(block_tiny_chunks).strip()
            if len(tiny_joined) > 15:
                _add(
                    "hidden_text",
                    "medium",
                    (
                        f"Hidden text block with tiny font (<2.5pt, {len(tiny_joined)} chars): \"{tiny_joined[:120]}\""
                        if is_en
                        else f"Bloque de texto oculto con fuente diminuta (<2.5pt, {len(tiny_joined)} chars): \"{tiny_joined[:120]}\""
                    ),
                    loc,
                )

            offpage_joined = " ".join(block_offpage_chunks).strip()
            if len(offpage_joined) > 15:
                _add(
                    "hidden_text",
                    "medium",
                    (
                        f"Hidden text block outside visible page bounds ({len(offpage_joined)} chars): \"{offpage_joined[:120]}\""
                        if is_en
                        else f"Bloque de texto fuera del área visible de página ({len(offpage_joined)} chars): \"{offpage_joined[:120]}\""
                    ),
                    loc,
                )

            white_joined = " ".join(block_white_chunks).strip()
            if len(white_joined) > 15:
                _add(
                    "hidden_text",
                    "low",
                    (
                        f"White/near-white text without injection pattern ({len(white_joined)} chars, possible dark-background header): \"{white_joined[:100]}\""
                        if is_en
                        else f"Texto blanco/casi blanco sin patrón de inyección ({len(white_joined)} chars, posible encabezado sobre fondo oscuro): \"{white_joined[:100]}\""
                    ),
                    loc,
                )

        joined_page = " ".join(full_page_chunks)
        for pat_name, pat in _PROMPT_INJECTION_PATTERNS:
            m = pat.search(joined_page)
            if m:
                start = max(0, m.start() - 35)
                end = min(len(joined_page), m.end() + 70)
                snippet = " ".join(joined_page[start:end].split())
                _add(
                    "prompt_injection",
                    "high",
                    (
                        f"Prompt injection pattern ({pat_name}) detected: \"{snippet[:140]}\""
                        if is_en
                        else f"Patrón de prompt injection ({pat_name}) detectado: \"{snippet[:140]}\""
                    ),
                    loc,
                )

    return alerts


def _check_metadata_and_actions(doc: fitz.Document, pdf_bytes: bytes, *, is_en: bool = False) -> list[ForensicAlert]:
    """Check 3: Dangerous PDF actions (high) and post-creation graphics editor metadata (medium)."""
    alerts: list[ForensicAlert] = []

    dangerous_found: list[str] = []
    for token in _DANGEROUS_PDF_TOKENS:
        pattern = re.compile(re.escape(token) + rb"(?=[\s\[\(\/<>])")
        if pattern.search(pdf_bytes):
            dangerous_found.append(token.decode("ascii"))

    if dangerous_found:
        alerts.append(
            ForensicAlert(
                type="suspicious_metadata",
                severity="high",
                detail=(
                    f"Potentially dangerous embedded PDF objects or actions: {', '.join(dangerous_found)}."
                    if is_en
                    else f"Objetos o acciones potencialmente peligrosas incrustadas en el PDF: {', '.join(dangerous_found)}."
                ),
                location="PDF Structure",
            )
        )

    meta = doc.metadata or {}
    creator = (meta.get("creator") or "").strip()
    producer = (meta.get("producer") or "").strip()
    creation_date = (meta.get("creationDate") or "").strip()
    mod_date = (meta.get("modDate") or "").strip()

    combined_sw = f"{creator} {producer}".lower()
    matched_editors = [ed.title() for ed in _SUSPICIOUS_GRAPHICS_EDITORS if ed in combined_sw]

    norm_created = _normalize_pdf_date(creation_date)
    norm_mod = _normalize_pdf_date(mod_date)
    if matched_editors and norm_created and norm_mod and norm_mod > norm_created:
        alerts.append(
            ForensicAlert(
                type="suspicious_metadata",
                severity="medium",
                detail=(
                    f"PDF modified after creation ({creation_date} → {mod_date}) "
                    f"with graphics editing software ({', '.join(matched_editors)})."
                    if is_en
                    else f"PDF modificado después de su creación ({creation_date} → {mod_date}) "
                    f"con software de edición gráfica ({', '.join(matched_editors)})."
                ),
                location="PDF Metadata",
            )
        )

    return alerts


def _compute_dhash64(image_bytes: bytes) -> Optional[int]:
    """Compute a 64-bit difference hash (dHash) using Pillow (9x8 grayscale)."""
    try:
        from PIL import Image
    except ImportError:
        logger.debug("Pillow not available; skipping perceptual image dHash.")
        return None

    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            gray = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
            getter = getattr(gray, "get_flattened_data", None) or gray.getdata
            pixels = list(getter())
    except Exception:
        return None

    bits = 0
    for row in range(8):
        offset = row * 9
        for col in range(8):
            if pixels[offset + col] > pixels[offset + col + 1]:
                bits |= 1 << (row * 8 + col)
    return bits


def _check_duplicate_images(doc: fitz.Document, *, is_en: bool = False) -> list[ForensicAlert]:
    """Check 4: Max 40 images >80x80px, ignore >=3-page logos/headers, dHash Hamming <= 5."""
    xref_pages: dict[int, set[int]] = defaultdict(set)
    candidates: list[tuple[int, int, int, int, int]] = []
    seen_page_xref: set[tuple[int, int]] = set()

    for page_idx in range(len(doc)):
        page_num = page_idx + 1
        try:
            images = doc[page_idx].get_images(full=True)
        except Exception:
            continue
        for info in images:
            xref = int(info[0])
            xref_pages[xref].add(page_num)

    img_deadline = time.monotonic() + 12.0
    for page_idx in range(min(len(doc), 200)):
        if len(candidates) >= 40 or time.monotonic() > img_deadline:
            break
        page_num = page_idx + 1
        try:
            images = doc[page_idx].get_images(full=True)
        except Exception:
            continue

        for info in images:
            if len(candidates) >= 40:
                break
            xref = int(info[0])
            if len(xref_pages[xref]) >= 3:
                continue
            if (page_num, xref) in seen_page_xref:
                continue
            seen_page_xref.add((page_num, xref))

            try:
                base = doc.extract_image(xref)
            except Exception:
                continue
            if not base:
                continue

            width = int(base.get("width", 0) or 0)
            height = int(base.get("height", 0) or 0)
            if width <= 80 or height <= 80:
                continue

            img_bytes = base.get("image")
            if not img_bytes:
                continue

            dhash = _compute_dhash64(img_bytes)
            if dhash is None:
                continue

            candidates.append((page_num, xref, width, height, dhash))

    n_cand = len(candidates)
    parent = list(range(n_cand))

    def _find(idx: int) -> int:
        while parent[idx] != idx:
            parent[idx] = parent[parent[idx]]
            idx = parent[idx]
        return idx

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(n_cand):
        hi = candidates[i][4]
        for j in range(i + 1, n_cand):
            if (hi ^ candidates[j][4]).bit_count() <= 5:
                _union(i, j)

    cluster_pages: dict[int, set[int]] = defaultdict(set)
    for i in range(n_cand):
        cluster_pages[_find(i)].add(candidates[i][0])

    filtered = [
        candidates[i] for i in range(n_cand) if len(cluster_pages[_find(i)]) < 3
    ]

    alerts: list[ForensicAlert] = []
    seen_pairs: set[tuple[int, int, int, int]] = set()

    for i in range(len(filtered)):
        p1, x1, w1, h1, h1_val = filtered[i]
        for j in range(i + 1, len(filtered)):
            p2, x2, w2, h2, h2_val = filtered[j]
            if p1 == p2:
                continue
            dist = (h1_val ^ h2_val).bit_count()
            if dist <= 5:
                pair = (min(p1, p2), max(p1, p2), min(x1, x2), max(x1, x2))
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                alerts.append(
                    ForensicAlert(
                        type="duplicate_image",
                        severity="medium",
                        detail=(
                            f"Potential duplicated image or panel between p. {min(p1, p2)} and p. {max(p1, p2)} "
                            f"({max(w1, w2)}×{max(h1, h2)}px, dHash Hamming={dist})."
                            if is_en
                            else f"Posible imagen o panel duplicado entre pág. {min(p1, p2)} y pág. {max(p1, p2)} "
                            f"({max(w1, w2)}×{max(h1, h2)}px, dHash Hamming={dist})."
                        ),
                        location=f"Page {min(p1, p2)} vs. Page {max(p1, p2)}",
                    )
                )
                if len(alerts) >= 15:
                    return alerts

    return alerts


def _strip_jupyter_magics(source: str) -> str:
    """Filter out IPython/Jupyter magic (%) and shell (!) lines before AST parsing."""
    cleaned_lines: list[str] = []
    for line in source.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("%") or stripped.startswith("!"):
            cleaned_lines.append("")
        else:
            cleaned_lines.append(line)
    return "\n".join(cleaned_lines)


def _extract_python_source(path: Path) -> Optional[str]:
    suffix = path.suffix.lower()
    if suffix == ".py":
        return path.read_text(encoding="utf-8", errors="replace")
    if suffix == ".ipynb":
        nb = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        cells = nb.get("cells", [])
        chunks: list[str] = []
        for cell in cells:
            if cell.get("cell_type") == "code":
                src = cell.get("source", [])
                cell_code = "".join(str(s) for s in src) if isinstance(src, list) else str(src)
                chunks.append(_strip_jupyter_magics(cell_code))
        return "\n\n".join(chunks)
    return None


def _check_code_ast(filename: str, source: str, *, is_en: bool = False) -> list[ForensicAlert]:
    """Check 5: Static AST audit for eval, exec, subprocess, os.system, pickle.loads (high)."""
    alerts: list[ForensicAlert] = []
    tree = ast.parse(source, filename=filename)

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        lineno = getattr(node, "lineno", None)
        loc = f"{filename}:{lineno}" if lineno is not None else filename

        if isinstance(node.func, ast.Name) and node.func.id in _DANGEROUS_CALL_NAMES:
            alerts.append(
                ForensicAlert(
                    type="dangerous_code",
                    severity="high",
                    detail=(
                        f"Dangerous call `{node.func.id}()` detected by static AST analysis."
                        if is_en
                        else f"Llamada peligrosa a `{node.func.id}()` detectada en análisis estático AST."
                    ),
                    location=loc,
                )
            )
        elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            pair = (node.func.value.id, node.func.attr)
            if pair in _DANGEROUS_ATTR_CALLS or node.func.value.id == "subprocess":
                alerts.append(
                    ForensicAlert(
                        type="dangerous_code",
                        severity="high",
                        detail=(
                            f"Potentially dangerous call `{node.func.value.id}.{node.func.attr}()` detected by static AST analysis."
                            if is_en
                            else f"Llamada potencialmente peligrosa `{node.func.value.id}.{node.func.attr}()` detectada en análisis estático AST."
                        ),
                        location=loc,
                    )
                )

    return alerts[:20]


def _build_compact_summary(audit: ForensicAudit, *, language: str = "es") -> str:
    """Build a concise summary (<= ~350 tokens) focusing on SHA-256 and medium/high alerts."""
    is_en = (language or "es").strip().lower().startswith("en")
    actionable = [a for a in audit.alerts if a.severity in ("medium", "high")]
    low_count = sum(1 for a in audit.alerts if a.severity == "low")
    short_sha = audit.sha256[:16] if len(audit.sha256) >= 16 else audit.sha256

    lines: list[str] = [
        (
            f"Deterministic forensic integrity — SHA-256: {short_sha}… "
            f"| Status: {'CLEAN' if audit.clean else f'{len(actionable)} actionable alert(s)'}."
            if is_en
            else f"Integridad forense determinista — SHA-256: {short_sha}… "
            f"| Estado: {'LIMPIO' if audit.clean else f'{len(actionable)} alerta(s) relevantes'}."
        ),
    ]
    if audit.supplementary_hashes:
        lines.append(
            f"Supplements verified with SHA-256: {len(audit.supplementary_hashes)}."
            if is_en
            else f"Suplementos verificados con SHA-256: {len(audit.supplementary_hashes)}."
        )

    if actionable:
        lines.append("Verified alerts (medium/high):" if is_en else "Alertas verificadas (medium/high):")
        for alert in actionable[:8]:
            loc = f" [{alert.location}]" if alert.location else ""
            lines.append(f"- ({alert.severity.upper()} · {alert.type}){loc}: {alert.detail[:160]}")
    else:
        lines.append(
            "No medium/high security or forensic manipulation alerts detected."
            if is_en
            else "Sin alertas de seguridad ni manipulación forense de severidad medium/high."
        )

    if low_count > 0:
        lines.append(
            f"({low_count} low-severity observation(s) omitted from LLM context.)"
            if is_en
            else f"({low_count} observación(es) de severidad low omitidas del contexto LLM.)"
        )

    summary = "\n".join(lines)
    return summary[:1200]


def build_llm_forensic_context(
    audit: Optional[ForensicAudit],
    *,
    language: str = "en",
) -> Optional[str]:
    """Return ONLY summary + medium/high alerts for LLM prompts (strictly omits low alerts)."""
    if audit is None:
        return None
    is_en = (language or "en").strip().lower().startswith("en")
    actionable = [a for a in audit.alerts if a.severity in ("medium", "high")]
    lines = [
        (
            "=== DETERMINISTIC DIGITAL FORENSICS (VERIFIED FACTS) ==="
            if is_en
            else "=== AUDITORÍA FORENSE DETERMINISTA (HECHOS VERIFICADOS) ==="
        ),
        audit.summary,
    ]
    if actionable:
        lines.append(
            "MANDATORY INSTRUCTION: Medium/high forensic alerts exist above. "
            "Document them explicitly in `reporting_gaps.documented_problems` and weigh them in the verdict."
            if is_en
            else "INSTRUCCIÓN OBLIGATORIA: Existen alertas forenses de severidad medium/high arriba. "
            "Debes documentarlas explícitamente en `reporting_gaps.documented_problems` y "
            "ponderarlas en tu veredicto y `recommendation`."
        )
    return "\n".join(lines)


def run_forensic_audit(
    pdf_path: Optional[Path] = None,
    supplement_paths: Optional[list[Path]] = None,
    *,
    language: str = "es",
) -> ForensicAudit:
    """Run all deterministic forensic checks with strict per-check and top-level fail-safe."""
    is_en = (language or "es").strip().lower().startswith("en")
    try:
        alerts: list[ForensicAlert] = []
        supplementary_hashes: dict[str, str] = {}

        for raw_supp in supplement_paths or []:
            supp_path = Path(raw_supp)
            if not supp_path.is_file():
                continue
            try:
                supplementary_hashes[supp_path.name] = compute_sha256(supp_path)
            except Exception as exc:
                alerts.append(
                    ForensicAlert(
                        type="processing_error",
                        severity="medium",
                        detail=(
                            f"Could not compute SHA-256 for supplement {supp_path.name}: {exc}"
                            if is_en
                            else f"No se pudo calcular SHA-256 de suplemento {supp_path.name}: {exc}"
                        ),
                        location=supp_path.name,
                    )
                )

            if supp_path.suffix.lower() in {".py", ".ipynb"}:
                try:
                    source = _extract_python_source(supp_path)
                    if source is not None:
                        alerts.extend(_check_code_ast(supp_path.name, source, is_en=is_en))
                except Exception as exc:
                    alerts.append(
                        ForensicAlert(
                            type="processing_error",
                            severity="low",
                            detail=(
                                f"AST analysis error on {supp_path.name}: {exc}"
                                if is_en
                                else f"Error al analizar AST de {supp_path.name}: {exc}"
                            ),
                            location=supp_path.name,
                        )
                    )

        if pdf_path is None:
            clean = not any(a.severity in ("medium", "high") for a in alerts)
            return ForensicAudit(
                sha256="not_applicable",
                supplementary_hashes=supplementary_hashes,
                alerts=alerts,
                clean=clean,
                summary=(
                    "No PDF binary available (DOI/metadata mode)."
                    if is_en
                    else "Sin binario PDF disponible (modo DOI/metadatos)."
                ),
            )

        pdf_file = Path(pdf_path)

        pdf_sha = "unavailable"
        try:
            pdf_sha = compute_sha256(pdf_file)
        except Exception as exc:
            alerts.append(
                ForensicAlert(
                    type="processing_error",
                    severity="high",
                    detail=(
                        f"Error computing PDF SHA-256: {exc}"
                        if is_en
                        else f"Error al calcular SHA-256 del PDF: {exc}"
                    ),
                    location=pdf_file.name,
                )
            )

        pdf_bytes = b""
        doc: Optional[fitz.Document] = None
        try:
            pdf_bytes = pdf_file.read_bytes()
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        except Exception as exc:
            alerts.append(
                ForensicAlert(
                    type="processing_error",
                    severity="high",
                    detail=(
                        f"Could not open PDF binary for forensic inspection: {exc}"
                        if is_en
                        else f"No se pudo abrir el binario PDF para inspección forense: {exc}"
                    ),
                    location=pdf_file.name,
                )
            )

        if doc is not None:
            try:
                try:
                    alerts.extend(_check_hidden_text_and_injection(doc, is_en=is_en))
                except Exception as exc:
                    alerts.append(
                        ForensicAlert(
                            type="processing_error",
                            severity="medium",
                            detail=(
                                f"Hidden text / prompt injection inspection failed: {exc}"
                                if is_en
                                else f"Fallo en inspección de texto oculto/inyección: {exc}"
                            ),
                            location="Text Forensics",
                        )
                    )

                try:
                    alerts.extend(_check_metadata_and_actions(doc, pdf_bytes, is_en=is_en))
                except Exception as exc:
                    alerts.append(
                        ForensicAlert(
                            type="processing_error",
                            severity="medium",
                            detail=(
                                f"PDF metadata inspection failed: {exc}"
                                if is_en
                                else f"Fallo en inspección de metadatos PDF: {exc}"
                            ),
                            location="PDF Metadata",
                        )
                    )

                try:
                    alerts.extend(_check_duplicate_images(doc, is_en=is_en))
                except Exception as exc:
                    alerts.append(
                        ForensicAlert(
                            type="processing_error",
                            severity="medium",
                            detail=(
                                f"Perceptual image analysis failed: {exc}"
                                if is_en
                                else f"Fallo en análisis perceptual de imágenes: {exc}"
                            ),
                            location="Image Forensics",
                        )
                    )
            finally:
                doc.close()

        clean = not any(a.severity in ("medium", "high") for a in alerts)
        audit = ForensicAudit(
            sha256=pdf_sha,
            supplementary_hashes=supplementary_hashes,
            alerts=alerts,
            clean=clean,
        )
        audit.summary = _build_compact_summary(audit, language=language)
        return audit

    except Exception as exc:
        logger.warning("Unhandled exception in run_forensic_audit: %s", exc)
        return ForensicAudit(
            sha256="unavailable",
            supplementary_hashes={},
            alerts=[
                ForensicAlert(
                    type="processing_error",
                    severity="high",
                    detail=(
                        f"Unhandled error in forensic module: {exc}"
                        if is_en
                        else f"Error no controlado en módulo forense: {exc}"
                    ),
                    location="ForensicEngine",
                )
            ],
            clean=False,
            summary=(
                f"Forensic audit interrupted by processing error: {exc}"[:350]
                if is_en
                else f"Auditoría forense interrumpida por error de procesamiento: {exc}"[:350]
            ),
        )
