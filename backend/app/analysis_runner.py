"""Sandboxed scientific code/notebook re-analysis runner and static methodological code auditor.

Capabilities:
1. Static scientific code audit (.py, .ipynb, .r, .rmd, .qmd, .m, .jl, .do) catching:
   - Data leakage (fit/fit_transform before train_test_split)
   - Suspicious p-value halving / silent exception swallowing / hardcoded metrics
   - Missing random seeds in stochastic routines
   - Dangerous/network operations (safety gate before sandbox execution)
2. Isolated subprocess sandbox execution for safe .py / .ipynb (and optional .R via Rscript):
   - Runs in an ephemeral temp directory with copies of all supplements (read-only originals)
   - Blocks outbound network sockets, process spawning, and writes outside sandbox
   - Strips API keys/secrets from child process environment and enforces strict timeouts
3. Builds compact line-numbered (`filename:line`) code & supplement context for LLM verification.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.security_ingest import MAX_SUPPLEMENT_BYTES, is_sandbox_data_file

logger = logging.getLogger(__name__)

_CODE_EXTENSIONS = frozenset({".py", ".ipynb", ".r", ".rmd", ".qmd", ".m", ".jl", ".do", ".sql"})
_TEXT_SUPPLEMENT_EXTENSIONS = frozenset({".json", ".txt", ".md", ".yaml", ".yml", ".xml", ".tex", ".bib"})

_DANGEROUS_PYTHON_CALLS = frozenset({"eval", "exec", "compile", "__import__"})
_DANGEROUS_PYTHON_MODULES = frozenset(
    {
        "subprocess",
        "socket",
        "urllib",
        "requests",
        "httpx",
        "aiohttp",
        "http",
        "ftplib",
        "smtplib",
        "telnetlib",
        "webbrowser",
        "ctypes",
        "multiprocessing",
        "paramiko",
    }
)
_DANGEROUS_PYTHON_ATTRS = frozenset(
    {
        ("os", "system"),
        ("os", "popen"),
        ("os", "execv"),
        ("os", "execl"),
        ("os", "spawnv"),
        ("os", "remove"),
        ("os", "unlink"),
        ("os", "rmdir"),
        ("shutil", "rmtree"),
        ("pickle", "loads"),
        ("pickle", "load"),
    }
)
_DANGEROUS_R_RE = re.compile(
    r"\b(?:system|system2|shell|download\.file|install\.packages|unlink|file\.remove|pipe|socketConnection)\s*\(",
    re.IGNORECASE,
)

_R_P_HALVING_RE = re.compile(r"\bp(?:_?val(?:ue)?)?\s*/\s*2\b", re.IGNORECASE)
_HARDCODED_OUTLIER_DROP_RE = re.compile(
    r"\.drop\s*\(\s*\[[\d,\s]+\]",
    re.IGNORECASE,
)
_MISSING_PY_DEP_RE = re.compile(r"\b(?:ModuleNotFoundError|ImportError)\b")
_ARGPARSE_ERROR_RE = re.compile(
    r"(?:^|\n)\s*usage:\s|error:\s+the\s+following\s+arguments\s+are\s+required|"
    r"error:\s+unrecognized\s+arguments|error:\s+argument\s+",
    re.IGNORECASE,
)
_ENTRYPOINT_NAME_RE = re.compile(
    r"(?:^|[_\-\s])(main|run|analysis|analyze|reproduce|evaluate|eval|experiment|train|pipeline|audit)(?:$|[_\-\s.\d])",
    re.IGNORECASE,
)
_HELPER_NAME_SET = frozenset(
    {"utils", "util", "helpers", "helper", "config", "constants", "common", "types", "schemas", "__init__"}
)
_MAIN_GUARD_RE = re.compile(r"""if\s+__name__\s*==\s*['"]__main__['"]""")
_MISSING_R_DEP_RE = re.compile(
    r"(?:there\s+is\s+no\s+package\s+called|could\s+not\s+find\s+function|Error\s+in\s+library\s*\()",
    re.IGNORECASE,
)
_STOCHASTIC_NO_SEED_RE = re.compile(
    r"\b(train_test_split|KFold|StratifiedKFold|RandomForest(?:Classifier|Regressor)|GradientBoosting(?:Classifier|Regressor))\s*\(([^)]*)\)",
)

_MAX_SCRIPTS_TO_RUN = 4
_PER_SCRIPT_TIMEOUT_SECONDS = 15.0
_TOTAL_EXEC_BUDGET_SECONDS = 40.0


class CodeAuditFinding(BaseModel):
    """Single static scientific/methodological code finding with exact file:line."""

    severity: Literal["low", "medium", "high"]
    category: Literal[
        "data_leakage",
        "statistical_bug",
        "reproducibility",
        "silent_error",
        "dangerous_operation",
        "syntax_error",
    ]
    location: str
    detail: str


class ScriptExecutionResult(BaseModel):
    """Outcome of attempting sandboxed re-execution of a supplemental analysis script."""

    filename: str
    language: str
    status: Literal["executed", "failed", "blocked", "skipped"]
    returncode: Optional[int] = None
    elapsed_seconds: float = 0.0
    stdout: str = ""
    stderr: str = ""
    created_files: list[str] = Field(default_factory=list)
    reason: Optional[str] = None


class ReanalysisAudit(BaseModel):
    """Aggregated results of sandboxed code execution, static code audit, and supplement text indexing."""

    executions: list[ScriptExecutionResult] = Field(default_factory=list)
    code_findings: list[CodeAuditFinding] = Field(default_factory=list)
    indexed_files: list[str] = Field(default_factory=list)
    code_context: str = ""
    summary: str = ""


def _strip_jupyter_magics(source: str) -> str:
    cleaned: list[str] = []
    for line in source.splitlines():
        s = line.lstrip()
        if s.startswith("%") or s.startswith("!"):
            cleaned.append(f"# [jupyter-magic-stripped] {line}")
        else:
            cleaned.append(line)
    return "\n".join(cleaned)


def extract_notebook_code_with_cells(path: Path) -> tuple[str, int]:
    """Extract executable Python source from a Jupyter notebook preserving cell headers."""
    nb = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    cells = nb.get("cells", []) if isinstance(nb, dict) else []
    blocks: list[str] = []
    code_count = 0
    for idx, cell in enumerate(cells, start=1):
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        code_count += 1
        src = cell.get("source", [])
        raw = "".join(str(x) for x in src) if isinstance(src, list) else str(src)
        blocks.append(f"# --- Cell {idx} ---\n{_strip_jupyter_magics(raw)}")
    return "\n\n".join(blocks), code_count


def _audit_python_source(filename: str, source: str) -> tuple[list[CodeAuditFinding], bool]:
    """Static AST + scientific heuristic audit. Returns (findings, is_safe_to_execute)."""
    findings: list[CodeAuditFinding] = []
    safe_to_execute = True

    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        findings.append(
            CodeAuditFinding(
                severity="high",
                category="syntax_error",
                location=f"{filename}:{exc.lineno or 1}",
                detail=f"Python SyntaxError prevents execution: {exc.msg}",
            )
        )
        return findings, False

    def _check_scope_leakage(scope_stmts: list[ast.stmt]) -> Optional[tuple[int, str, int]]:
        """Detect `.fit()` / `.fit_transform()` before `train_test_split()` within the SAME lexical scope."""
        scope_fits: list[tuple[int, str]] = []
        scope_splits: list[int] = []

        def _visit_same_scope(node: ast.AST) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return
            if isinstance(node, ast.Call):
                ln = getattr(node, "lineno", 1)
                if isinstance(node.func, ast.Name) and node.func.id == "train_test_split":
                    scope_splits.append(ln)
                elif isinstance(node.func, ast.Attribute) and node.func.attr in {"fit_transform", "fit"}:
                    scope_fits.append((ln, node.func.attr))
            for child in ast.iter_child_nodes(node):
                _visit_same_scope(child)

        for stmt in scope_stmts:
            _visit_same_scope(stmt)

        if scope_splits and scope_fits:
            first_split = min(scope_splits)
            for ft_line, attr in sorted(scope_fits, key=lambda x: x[0]):
                if ft_line < first_split:
                    return ft_line, attr, first_split
        return None

    for node in ast.walk(tree):
        lineno = getattr(node, "lineno", 1)
        loc = f"{filename}:{lineno}"

        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod in _DANGEROUS_PYTHON_MODULES:
                    safe_to_execute = False
                    findings.append(
                        CodeAuditFinding(
                            severity="medium",
                            category="dangerous_operation",
                            location=loc,
                            detail=f"Sandbox execution blocked due to restricted import `{alias.name}`.",
                        )
                    )
        elif isinstance(node, ast.ImportFrom):
            root_mod = (node.module or "").split(".")[0]
            if root_mod in _DANGEROUS_PYTHON_MODULES:
                safe_to_execute = False
                findings.append(
                    CodeAuditFinding(
                        severity="medium",
                        category="dangerous_operation",
                        location=loc,
                        detail=f"Sandbox execution blocked due to restricted import from `{node.module}`.",
                    )
                )

        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                fname = node.func.id
                if fname in _DANGEROUS_PYTHON_CALLS:
                    safe_to_execute = False
                    findings.append(
                        CodeAuditFinding(
                            severity="high",
                            category="dangerous_operation",
                            location=loc,
                            detail=f"Dangerous call `{fname}()` blocks sandbox execution.",
                        )
                    )
            elif isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                if isinstance(node.func.value, ast.Name):
                    pair = (node.func.value.id, attr)
                    if pair in _DANGEROUS_PYTHON_ATTRS or node.func.value.id == "subprocess":
                        safe_to_execute = False
                        findings.append(
                            CodeAuditFinding(
                                severity="high",
                                category="dangerous_operation",
                                location=loc,
                                detail=f"Restricted call `{node.func.value.id}.{attr}()` blocks sandbox execution.",
                            )
                        )

        elif isinstance(node, ast.ExceptHandler):
            if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                findings.append(
                    CodeAuditFinding(
                        severity="low",
                        category="silent_error",
                        location=loc,
                        detail="Bare/silent `except: pass` block may hide runtime computation errors.",
                    )
                )

    candidate_scopes: list[list[ast.stmt]] = [list(tree.body)]
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            candidate_scopes.append(list(node.body))
    for stmts in candidate_scopes:
        leak = _check_scope_leakage(stmts)
        if leak is not None:
            ft_line, attr, first_split = leak
            findings.append(
                CodeAuditFinding(
                    severity="high",
                    category="data_leakage",
                    location=f"{filename}:{ft_line}",
                    detail=(
                        f"Potential data leakage: `.{attr}()` called at line {ft_line} BEFORE "
                        f"`train_test_split()` at line {first_split} in the same scope (fit must occur on training fold only)."
                    ),
                )
            )
            break

    for line_no, raw_line in enumerate(source.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _R_P_HALVING_RE.search(stripped):
            findings.append(
                CodeAuditFinding(
                    severity="medium",
                    category="statistical_bug",
                    location=f"{filename}:{line_no}",
                    detail=f"Manual p-value halving detected (`{stripped[:100]}`); verify one-tailed justification.",
                )
            )
        if _HARDCODED_OUTLIER_DROP_RE.search(stripped):
            findings.append(
                CodeAuditFinding(
                    severity="medium",
                    category="reproducibility",
                    location=f"{filename}:{line_no}",
                    detail=f"Hardcoded row/index slicing or drop detected (`{stripped[:100]}`); check against Methods.",
                )
            )
        for m in _STOCHASTIC_NO_SEED_RE.finditer(stripped):
            if "random_state" not in m.group(2):
                findings.append(
                    CodeAuditFinding(
                        severity="low",
                        category="reproducibility",
                        location=f"{filename}:{line_no}",
                        detail=f"Stochastic call `{m.group(1)}()` lacks explicit `random_state` seed.",
                    )
                )

    return findings[:20], safe_to_execute


def _audit_r_source(filename: str, source: str) -> tuple[list[CodeAuditFinding], bool]:
    findings: list[CodeAuditFinding] = []
    safe = True
    for line_no, raw_line in enumerate(source.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _DANGEROUS_R_RE.search(stripped):
            safe = False
            findings.append(
                CodeAuditFinding(
                    severity="high",
                    category="dangerous_operation",
                    location=f"{filename}:{line_no}",
                    detail=f"Restricted shell/network/delete call in R script blocks sandbox execution: `{stripped[:90]}`.",
                )
            )
        if _R_P_HALVING_RE.search(stripped):
            findings.append(
                CodeAuditFinding(
                    severity="medium",
                    category="statistical_bug",
                    location=f"{filename}:{line_no}",
                    detail=f"Manual p-value halving detected in R script: `{stripped[:90]}`.",
                )
            )
    return findings[:15], safe


_PYTHON_SANDBOX_SHIM = r'''
import builtins
import os
import pathlib
import runpy
import socket
import subprocess
import sys

_SANDBOX_ROOT = pathlib.Path(sys.argv[1]).resolve()
_TARGET_SCRIPT = pathlib.Path(sys.argv[2]).resolve()
_RUN_CWD = pathlib.Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else _TARGET_SCRIPT.parent

def _blocked_network(*args, **kwargs):
    raise PermissionError("Outbound network access is disabled in SciTrace sandbox.")

def _blocked_proc(*args, **kwargs):
    raise PermissionError("Subprocess execution is disabled in SciTrace sandbox.")

socket.create_connection = _blocked_network
socket.socket.connect = _blocked_network
socket.socket.connect_ex = _blocked_network
os.system = _blocked_proc
os.popen = _blocked_proc
subprocess.Popen = _blocked_proc
subprocess.run = _blocked_proc
subprocess.call = _blocked_proc

_orig_open = builtins.open

def _safe_open(file, mode="r", *args, **kwargs):
    write_intent = any(ch in str(mode) for ch in ("w", "a", "x", "+"))
    if write_intent and isinstance(file, (str, os.PathLike)):
        resolved = pathlib.Path(file).resolve()
        try:
            resolved.relative_to(_SANDBOX_ROOT)
        except ValueError:
            raise PermissionError(f"Write outside sandbox denied: {resolved}")
    return _orig_open(file, mode, *args, **kwargs)

builtins.open = _safe_open
os.chdir(str(_RUN_CWD))
sys.path.insert(0, str(_TARGET_SCRIPT.parent))
if str(_SANDBOX_ROOT) not in sys.path:
    sys.path.insert(0, str(_SANDBOX_ROOT))
sys.argv = [str(_TARGET_SCRIPT)]
runpy.run_path(str(_TARGET_SCRIPT), run_name="__main__")
'''


def _sanitized_child_env() -> dict[str, str]:
    """Build child env without leaking API keys or credentials."""
    env: dict[str, str] = {}
    for k, v in os.environ.items():
        ku = k.upper()
        if any(tok in ku for tok in ("API_KEY", "SECRET", "TOKEN", "PASSWORD", "CREDENTIAL", "AUTH")):
            continue
        env[k] = v
    env["PYTHONIOENCODING"] = "utf-8"
    env["MPLBACKEND"] = "Agg"
    env["SCITRACE_SANDBOX"] = "1"
    return env


_SANDBOX_IGNORED_DIRS = frozenset({".git", ".venv", "venv", "__pycache__", "node_modules", ".pytest_cache"})


def _script_priority_score(path: Path, kind: str, source: Optional[str] = None) -> int:
    """Rank runnable scripts so main/analysis entrypoints run before helper modules."""
    score = 0
    stem = path.stem.lower()
    if _ENTRYPOINT_NAME_RE.search(stem):
        score += 3
    if stem in _HELPER_NAME_SET:
        score -= 2
    if kind == "ipynb":
        score += 2
    if source and _MAIN_GUARD_RE.search(source):
        score += 4
    return score


def _collect_sibling_sandbox_data_files(
    script_paths: list[Path],
    already_included: set[Path],
    *,
    max_files: int = 30,
) -> list[Path]:
    """Find nearby scientific data files (<= 25 MB) next to scripts or in sibling data/ folders."""
    discovered: list[Path] = []
    seen = set(already_included)
    search_dirs: list[Path] = []
    seen_dirs: set[Path] = set()

    for sp in script_paths:
        parent = sp.parent.resolve()
        candidates_dirs = [parent, parent / "data", parent.parent / "data"]
        for d in candidates_dirs:
            if d in seen_dirs or not d.is_dir():
                continue
            if d.name in _SANDBOX_IGNORED_DIRS or d.name.startswith("."):
                continue
            seen_dirs.add(d)
            search_dirs.append(d)

    for directory in search_dirs:
        if len(discovered) >= max_files:
            break
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            continue
        for entry in entries:
            if len(discovered) >= max_files:
                break
            if not entry.is_file():
                continue
            resolved = entry.resolve()
            if resolved in seen:
                continue
            if not is_sandbox_data_file(resolved):
                continue
            try:
                size = resolved.stat().st_size
            except OSError:
                continue
            if 0 < size <= MAX_SUPPLEMENT_BYTES:
                seen.add(resolved)
                discovered.append(resolved)
    return discovered


def _copy_supplements_to_sandbox(
    supplement_paths: list[Path],
    sandbox_dir: Path,
    *,
    extra_data_paths: Optional[list[Path]] = None,
) -> dict[Path, Path]:
    """Copy supplements and attached scientific data files (<= 25 MB) into sandbox_dir."""
    mapping: dict[Path, Path] = {}
    valid_paths: list[Path] = []
    seen_src: set[Path] = set()

    for raw in [*(supplement_paths or []), *(extra_data_paths or [])]:
        p = Path(raw)
        if not p.is_file():
            continue
        resolved = p.resolve()
        if resolved in seen_src:
            continue
        try:
            size = resolved.stat().st_size
        except OSError:
            continue
        if size <= 0 or size > MAX_SUPPLEMENT_BYTES:
            continue
        seen_src.add(resolved)
        valid_paths.append(resolved)

    if not valid_paths:
        return mapping

    try:
        common_root = Path(os.path.commonpath([str(p.parent) for p in valid_paths]))
    except ValueError:
        common_root = None

    for src in valid_paths:
        if common_root is not None:
            try:
                rel = src.relative_to(common_root)
            except ValueError:
                rel = Path(src.name)
        else:
            rel = Path(src.name)
        dest = sandbox_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(src, dest)
            mapping[src] = dest
            root_alias = sandbox_dir / src.name
            if not root_alias.exists():
                shutil.copy2(src, root_alias)
        except Exception:
            continue
    return mapping


def _execute_python_sandboxed(
    original_path: Path,
    *,
    sandbox_dir: Path,
    target_script: Path,
    display_name: str,
    timeout: float = _PER_SCRIPT_TIMEOUT_SECONDS,
) -> ScriptExecutionResult:
    shim_path = sandbox_dir / "_scitrace_sandbox_shim.py"
    shim_path.write_text(_PYTHON_SANDBOX_SHIM, encoding="utf-8")

    before_files = {p.relative_to(sandbox_dir).as_posix() for p in sandbox_dir.rglob("*") if p.is_file()}
    start = time.perf_counter()
    env = _sanitized_child_env()
    try:
        run_cwd = target_script.parent
        proc = subprocess.run(
            [sys.executable, str(shim_path), str(sandbox_dir), str(target_script), str(run_cwd)],
            cwd=str(run_cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if (
            proc.returncode != 0
            and "FileNotFoundError" in (proc.stderr or "")
            and target_script.parent.resolve() != sandbox_dir.resolve()
        ):
            remaining_retry = timeout - (time.perf_counter() - start)
            if remaining_retry >= 1.5:
                retry_proc = subprocess.run(
                    [sys.executable, str(shim_path), str(sandbox_dir), str(target_script), str(sandbox_dir)],
                    cwd=str(sandbox_dir),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=remaining_retry,
                )
                if retry_proc.returncode == 0 or "FileNotFoundError" not in (retry_proc.stderr or ""):
                    proc = retry_proc
        elapsed = round(time.perf_counter() - start, 2)
        after_files = {p.relative_to(sandbox_dir).as_posix() for p in sandbox_dir.rglob("*") if p.is_file()}
        created = sorted(f for f in (after_files - before_files) if not f.startswith("_scitrace_"))

        stdout = (proc.stdout or "").strip()[:4000]
        stderr = (proc.stderr or "").strip()[:2000]
        if proc.returncode == 0:
            return ScriptExecutionResult(
                filename=display_name,
                language="python",
                status="executed",
                returncode=0,
                elapsed_seconds=elapsed,
                stdout=stdout,
                stderr=stderr,
                created_files=created[:10],
            )
        if _MISSING_PY_DEP_RE.search(stderr):
            last_err = next((ln.strip() for ln in reversed(stderr.splitlines()) if ln.strip()), "Missing dependency")
            return ScriptExecutionResult(
                filename=display_name,
                language="python",
                status="skipped",
                returncode=proc.returncode,
                elapsed_seconds=elapsed,
                stdout=stdout,
                stderr=stderr,
                created_files=created[:10],
                reason=f"Missing Python dependency in sandbox (could not be run): {last_err[:180]}",
            )
        if proc.returncode == 2 or _ARGPARSE_ERROR_RE.search(stderr):
            last_err = next((ln.strip() for ln in reversed(stderr.splitlines()) if ln.strip()), "CLI arguments required")
            return ScriptExecutionResult(
                filename=display_name,
                language="python",
                status="skipped",
                returncode=proc.returncode,
                elapsed_seconds=elapsed,
                stdout=stdout,
                stderr=stderr,
                created_files=created[:10],
                reason=f"Script requires CLI arguments (argparse usage error; could not be run): {last_err[:180]}",
            )
        return ScriptExecutionResult(
            filename=display_name,
            language="python",
            status="failed",
            returncode=proc.returncode,
            elapsed_seconds=elapsed,
            stdout=stdout,
            stderr=stderr,
            created_files=created[:10],
            reason=f"Exited with code {proc.returncode}",
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = round(time.perf_counter() - start, 2)
        out_part = (exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""))[:1500]
        return ScriptExecutionResult(
            filename=display_name,
            language="python",
            status="failed",
            returncode=None,
            elapsed_seconds=elapsed,
            stdout=out_part.strip(),
            stderr=f"Execution timed out after {timeout:.0f}s.",
            reason="timeout",
        )
    except Exception as exc:
        elapsed = round(time.perf_counter() - start, 2)
        return ScriptExecutionResult(
            filename=display_name,
            language="python",
            status="failed",
            returncode=None,
            elapsed_seconds=elapsed,
            stderr=str(exc)[:1000],
            reason=str(exc)[:200],
        )


def _execute_r_sandboxed(
    sandbox_dir: Path,
    target_script: Path,
    display_name: str,
    timeout: float = _PER_SCRIPT_TIMEOUT_SECONDS,
) -> ScriptExecutionResult:
    rscript_bin = shutil.which("Rscript")
    if not rscript_bin:
        return ScriptExecutionResult(
            filename=display_name,
            language="r",
            status="skipped",
            reason="Rscript is not installed in this environment; static line-numbered review performed.",
        )

    before_files = {p.relative_to(sandbox_dir).as_posix() for p in sandbox_dir.rglob("*") if p.is_file()}
    start = time.perf_counter()
    env = _sanitized_child_env()
    try:
        proc = subprocess.run(
            [rscript_bin, "--vanilla", str(target_script)],
            cwd=str(target_script.parent),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if (
            proc.returncode != 0
            and target_script.parent.resolve() != sandbox_dir.resolve()
            and any(tok in (proc.stderr or "") for tok in ("cannot open file", "No such file or directory"))
        ):
            remaining_retry = timeout - (time.perf_counter() - start)
            if remaining_retry >= 1.5:
                retry_proc = subprocess.run(
                    [rscript_bin, "--vanilla", str(target_script)],
                    cwd=str(sandbox_dir),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=remaining_retry,
                )
                if retry_proc.returncode == 0:
                    proc = retry_proc
        elapsed = round(time.perf_counter() - start, 2)
        after_files = {p.relative_to(sandbox_dir).as_posix() for p in sandbox_dir.rglob("*") if p.is_file()}
        created = sorted(after_files - before_files)
        stdout = (proc.stdout or "").strip()[:4000]
        stderr = (proc.stderr or "").strip()[:2000]
        if proc.returncode != 0 and _MISSING_R_DEP_RE.search(stderr):
            last_err = next((ln.strip() for ln in reversed(stderr.splitlines()) if ln.strip()), "Missing R package")
            return ScriptExecutionResult(
                filename=display_name,
                language="r",
                status="skipped",
                returncode=proc.returncode,
                elapsed_seconds=elapsed,
                stdout=stdout,
                stderr=stderr,
                created_files=created[:10],
                reason=f"Missing R package in sandbox (could not be run): {last_err[:180]}",
            )
        return ScriptExecutionResult(
            filename=display_name,
            language="r",
            status="executed" if proc.returncode == 0 else "failed",
            returncode=proc.returncode,
            elapsed_seconds=elapsed,
            stdout=stdout,
            stderr=stderr,
            created_files=created[:10],
            reason=None if proc.returncode == 0 else f"Exited with code {proc.returncode}",
        )
    except subprocess.TimeoutExpired:
        return ScriptExecutionResult(
            filename=display_name,
            language="r",
            status="failed",
            elapsed_seconds=round(time.perf_counter() - start, 2),
            stderr=f"Rscript timed out after {timeout:.0f}s.",
            reason="timeout",
        )
    except Exception as exc:
        return ScriptExecutionResult(
            filename=display_name,
            language="r",
            status="failed",
            elapsed_seconds=round(time.perf_counter() - start, 2),
            stderr=str(exc)[:1000],
            reason=str(exc)[:200],
        )


def _format_numbered_excerpt(filename: str, text: str, max_chars: int = 3500) -> str:
    """Render file contents with exact `filename:line` prefixes for zero-hallucination code traceability."""
    out_lines: list[str] = []
    used = 0
    lines = text.splitlines()
    for idx, line in enumerate(lines, start=1):
        entry = f"{filename}:{idx} | {line}"
        if used + len(entry) + 1 > max_chars:
            out_lines.append(f"... [{filename} truncated at line {idx} of {len(lines)}]")
            break
        out_lines.append(entry)
        used += len(entry) + 1
    return "\n".join(out_lines)


def run_sandboxed_reanalysis(
    supplement_paths: Optional[list[Path]],
    *,
    supplementary_pdf_paths: Optional[list[Path]] = None,
    extra_data_paths: Optional[list[Path]] = None,
    execute_code: bool = True,
) -> ReanalysisAudit:
    """Audit code/text supplements with line numbers and safely execute eligible scripts in sandbox."""
    all_supps = [Path(p) for p in (supplement_paths or []) if Path(p).is_file()]
    supp_pdfs = [Path(p) for p in (supplementary_pdf_paths or []) if Path(p).is_file()]
    extra_data = [Path(p) for p in (extra_data_paths or []) if Path(p).is_file()]
    if not all_supps and not supp_pdfs:
        return ReanalysisAudit(summary="No code or text supplements attached.")

    executions: list[ScriptExecutionResult] = []
    code_findings: list[CodeAuditFinding] = []
    indexed_files: list[str] = []
    context_sections: list[str] = []
    total_context_budget = 12_000
    used_context_chars = 0

    runnable_queue: list[tuple[int, int, Path, str, Optional[str]]] = []

    for path in all_supps:
        ext = path.suffix.lower()
        if ext in {".csv", ".tsv", ".xlsx"}:
            continue

        if ext in _CODE_EXTENSIONS:
            indexed_files.append(path.name)
            try:
                if ext == ".ipynb":
                    py_src, cell_count = extract_notebook_code_with_cells(path)
                    f_list, is_safe = _audit_python_source(path.name, py_src)
                    code_findings.extend(f_list)
                    if execute_code:
                        if is_safe and py_src.strip():
                            prio = _script_priority_score(path, "ipynb", py_src)
                            runnable_queue.append((prio, len(runnable_queue), path, "ipynb", py_src))
                        elif not is_safe:
                            executions.append(
                                ScriptExecutionResult(
                                    filename=path.name,
                                    language="python",
                                    status="blocked",
                                    reason="Blocked by static safety gate (dangerous/network operation or syntax error).",
                                )
                            )
                    if used_context_chars < total_context_budget and py_src.strip():
                        excerpt = _format_numbered_excerpt(
                            path.name, py_src, max_chars=min(3200, total_context_budget - used_context_chars)
                        )
                        sec = f"### SUPPLEMENT CODE: {path.name} ({cell_count} code cells)\n{excerpt}"
                        context_sections.append(sec)
                        used_context_chars += len(sec)
                elif ext == ".py":
                    py_src = path.read_text(encoding="utf-8", errors="replace")
                    f_list, is_safe = _audit_python_source(path.name, py_src)
                    code_findings.extend(f_list)
                    if execute_code:
                        if is_safe and py_src.strip():
                            prio = _script_priority_score(path, "py", py_src)
                            runnable_queue.append((prio, len(runnable_queue), path, "py", None))
                        elif not is_safe:
                            executions.append(
                                ScriptExecutionResult(
                                    filename=path.name,
                                    language="python",
                                    status="blocked",
                                    reason="Blocked by static safety gate (dangerous/network operation or syntax error).",
                                )
                            )
                    if used_context_chars < total_context_budget and py_src.strip():
                        excerpt = _format_numbered_excerpt(
                            path.name, py_src, max_chars=min(3500, total_context_budget - used_context_chars)
                        )
                        sec = f"### SUPPLEMENT CODE: {path.name}\n{excerpt}"
                        context_sections.append(sec)
                        used_context_chars += len(sec)
                elif ext == ".r":
                    r_src = path.read_text(encoding="utf-8", errors="replace")
                    f_list, is_safe = _audit_r_source(path.name, r_src)
                    code_findings.extend(f_list)
                    if execute_code:
                        if is_safe and r_src.strip():
                            prio = _script_priority_score(path, "r", r_src)
                            runnable_queue.append((prio, len(runnable_queue), path, "r", None))
                        elif not is_safe:
                            executions.append(
                                ScriptExecutionResult(
                                    filename=path.name,
                                    language="r",
                                    status="blocked",
                                    reason="Blocked by static safety gate in R script.",
                                )
                            )
                    if used_context_chars < total_context_budget and r_src.strip():
                        excerpt = _format_numbered_excerpt(
                            path.name, r_src, max_chars=min(3200, total_context_budget - used_context_chars)
                        )
                        sec = f"### SUPPLEMENT CODE (R): {path.name}\n{excerpt}"
                        context_sections.append(sec)
                        used_context_chars += len(sec)
                else:
                    raw = path.read_text(encoding="utf-8", errors="replace")
                    if used_context_chars < total_context_budget and raw.strip():
                        excerpt = _format_numbered_excerpt(
                            path.name, raw, max_chars=min(2400, total_context_budget - used_context_chars)
                        )
                        sec = f"### SUPPLEMENT CODE ({ext.lstrip('.').upper()}): {path.name}\n{excerpt}"
                        context_sections.append(sec)
                        used_context_chars += len(sec)
            except Exception as exc:
                logger.warning("Failed to inspect code supplement %s: %s", path.name, exc)

        elif ext in _TEXT_SUPPLEMENT_EXTENSIONS:
            indexed_files.append(path.name)
            try:
                raw = path.read_text(encoding="utf-8", errors="replace")
                if used_context_chars < total_context_budget and raw.strip():
                    excerpt = _format_numbered_excerpt(
                        path.name, raw, max_chars=min(2400, total_context_budget - used_context_chars)
                    )
                    sec = f"### SUPPLEMENT TEXT: {path.name}\n{excerpt}"
                    context_sections.append(sec)
                    used_context_chars += len(sec)
            except Exception:
                continue

    if supp_pdfs:
        try:
            import pymupdf as fitz

            for spdf in supp_pdfs[:3]:
                indexed_files.append(spdf.name)
                try:
                    with fitz.open(str(spdf)) as sdoc:
                        chunks: list[str] = []
                        chars_used = 0
                        for pidx in range(min(len(sdoc), 15)):
                            ptxt = (sdoc[pidx].get_text("text") or "").strip()
                            if not ptxt:
                                continue
                            piece = f"[{spdf.name}, p. {pidx + 1}]\n{ptxt[:1200]}"
                            if chars_used + len(piece) > 3500:
                                break
                            chunks.append(piece)
                            chars_used += len(piece)
                        if chunks and used_context_chars < total_context_budget:
                            sec = f"### SUPPLEMENTARY PDF: {spdf.name}\n" + "\n\n".join(chunks)
                            context_sections.append(sec)
                            used_context_chars += len(sec)
                except Exception as exc:
                    logger.debug("Failed to read supplementary PDF %s: %s", spdf.name, exc)
        except Exception:
            pass

    if execute_code and runnable_queue:
        runnable_queue.sort(key=lambda item: (-item[0], item[1]))
        selected_scripts = [item[2] for item in runnable_queue[:_MAX_SCRIPTS_TO_RUN]]
        included_resolved = {p.resolve() for p in [*all_supps, *extra_data]}
        sibling_data = _collect_sibling_sandbox_data_files(selected_scripts, included_resolved)
        combined_extra_data = [*extra_data, *sibling_data]

        deadline = time.monotonic() + _TOTAL_EXEC_BUDGET_SECONDS
        with tempfile.TemporaryDirectory(prefix="scitrace_sandbox_") as tmp_root:
            sandbox_dir = Path(tmp_root)
            copied_map = _copy_supplements_to_sandbox(
                all_supps,
                sandbox_dir,
                extra_data_paths=combined_extra_data,
            )

            for _prio, _idx, script_path, kind, extracted_py in runnable_queue[:_MAX_SCRIPTS_TO_RUN]:
                if time.monotonic() > deadline:
                    executions.append(
                        ScriptExecutionResult(
                            filename=script_path.name,
                            language="r" if kind == "r" else "python",
                            status="skipped",
                            reason="Total sandbox execution time budget exceeded.",
                        )
                    )
                    continue

                remaining = max(3.0, min(_PER_SCRIPT_TIMEOUT_SECONDS, deadline - time.monotonic()))
                if kind == "py":
                    target = copied_map.get(script_path.resolve(), sandbox_dir / script_path.name)
                    res = _execute_python_sandboxed(
                        script_path,
                        sandbox_dir=sandbox_dir,
                        target_script=target,
                        display_name=script_path.name,
                        timeout=remaining,
                    )
                    executions.append(res)
                elif kind == "ipynb" and extracted_py is not None:
                    nb_script = sandbox_dir / f"{script_path.stem}_notebook.py"
                    nb_script.write_text(extracted_py, encoding="utf-8")
                    res = _execute_python_sandboxed(
                        script_path,
                        sandbox_dir=sandbox_dir,
                        target_script=nb_script,
                        display_name=script_path.name,
                        timeout=remaining,
                    )
                    executions.append(res)
                elif kind == "r":
                    target = copied_map.get(script_path.resolve(), sandbox_dir / script_path.name)
                    res = _execute_r_sandboxed(
                        sandbox_dir=sandbox_dir,
                        target_script=target,
                        display_name=script_path.name,
                        timeout=remaining,
                    )
                    executions.append(res)

    exec_lines: list[str] = []
    if executions:
        exec_lines.append("### SANDBOXED CODE RE-EXECUTION RESULTS")
        for ex in executions:
            hdr = f"- `{ex.filename}` ({ex.language}): status={ex.status} ({ex.elapsed_seconds}s)"
            if ex.returncode is not None:
                hdr += f", exit={ex.returncode}"
            if ex.reason:
                hdr += f" — {ex.reason}"
            exec_lines.append(hdr)
            if ex.stdout:
                exec_lines.append(f"  STDOUT ({ex.filename}):\n  " + ex.stdout[:2000].replace("\n", "\n  "))
            if ex.stderr:
                exec_lines.append(f"  STDERR ({ex.filename}):\n  " + ex.stderr[:800].replace("\n", "\n  "))
            if ex.created_files:
                exec_lines.append(f"  Created files: {', '.join(ex.created_files[:8])}")

    finding_lines: list[str] = []
    if code_findings:
        finding_lines.append("### STATIC SCIENTIFIC CODE AUDIT FINDINGS")
        for cf in code_findings[:12]:
            finding_lines.append(f"- [{cf.severity.upper()} · {cf.category} · {cf.location}] {cf.detail}")

    combined_parts: list[str] = []
    if exec_lines:
        combined_parts.append("\n".join(exec_lines))
    if finding_lines:
        combined_parts.append("\n".join(finding_lines))
    if context_sections:
        combined_parts.append("\n\n".join(context_sections))

    executed_ok = sum(1 for e in executions if e.status == "executed")
    executed_fail = sum(1 for e in executions if e.status == "failed")
    summary = (
        f"Sandboxed code/supplement analysis: {len(indexed_files)} file(s) indexed, "
        f"{executed_ok} script(s) executed cleanly, {executed_fail} failed, "
        f"{len(code_findings)} static code finding(s)."
    )

    return ReanalysisAudit(
        executions=executions,
        code_findings=code_findings,
        indexed_files=indexed_files,
        code_context="\n\n".join(combined_parts)[:16_000],
        summary=summary,
    )


def build_llm_reanalysis_context(audit: Optional[ReanalysisAudit]) -> Optional[str]:
    """Return formatted sandbox execution + line-numbered code/supplement context for LLM prompts."""
    if audit is None or not audit.code_context.strip():
        return None
    return (
        "=== SANDBOXED CODE RE-EXECUTION & LINE-NUMBERED SUPPLEMENTARY ARTIFACTS ===\n"
        f"{audit.summary}\n\n"
        f"{audit.code_context}\n\n"
        "MANDATORY INSTRUCTION: Cross-check the manuscript's claims and methods against the executed "
        "script STDOUT/STDERR and the line-numbered code/supplements above. If code execution contradicts "
        "reported numbers or reveals bugs (e.g., data leakage, wrong test, runtime crash), mark the "
        "relevant claim CONTRADICTED and cite the exact `filename:line`."
    )
