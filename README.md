# SciTrace — Automated Scientific Paper Audit & Re-Analysis System

**SciTrace** is a domain-agnostic scientific peer-review and research-integrity auditing system built to handle **any scientific paper folder** (PDF manuscript + optional data tables, analysis scripts, Jupyter notebooks, supplementary PDFs, or multi-paper collections).

It combines **deterministic pre-LLM re-analysis and forensics** (sandboxed Python/Jupyter/R script execution, automated statistical recomputation on raw CSV/TSV/XLSX datasets, StatCheck/GRIM verification, table-vs-text cross-checking, effect-size calculation, PDF forensics, and OpenAlex/Crossref retraction checks) with **multi-hop primary-source citation tracing**, **reasoning-first adversarial verification**, and **strict post-LLM anti-hallucination grounding**.

Every extracted claim is labeled strictly as **`Verified`**, **`Contradicted`**, or **`Cannot be assessed`**, with exact traceable locations (`paper_id`, section, page, table/figure, or `filename:line`) and built-in runtime & API cost telemetry.

---

## Quick Start — Single-Command Audit (Reproducibility)

### 1. Install Python dependencies (Python >= 3.11)

**Option A — `uv` (recommended, uses locked `uv.lock`):**
```bash
uv sync
```

**Option B — Standard `pip` (reads `pyproject.toml` directly; do NOT run `pip install -e .`):**
```bash
# Linux / macOS
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -c "import tomllib, subprocess, sys; deps = tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']; subprocess.check_call([sys.executable, '-m', 'pip', 'install', *deps])"
```
```powershell
# Windows (PowerShell)
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -c "import tomllib, subprocess, sys; deps = tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']; subprocess.check_call([sys.executable, '-m', 'pip', 'install', *deps])"
```

### 2. Configure an LLM API key

Copy `.env.example` to `.env` (or export an environment variable):

```bash
# Recommended (fast & lowest cost — Gemini 3.5 Flash-Lite, 1M context)
export GEMINI_API_KEY="AIza..."

# Or simply export an OpenAI key (SciTrace auto-routes to OpenAI gpt-4o-mini + gpt-4.1-mini strong model when LLM_BASE_URL is unset)
export OPENAI_API_KEY="sk-..."
```

*(Any OpenAI-compatible provider — Google AI Studio, OpenAI, OpenRouter, Groq, or local vLLM/Ollama — is supported via `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_STRONG_MODEL`, and `LLM_FALLBACK_MODEL`.)*

### 3. Run on any paper folder with ONE command

```bash
# Linux / macOS (single paper folder, single PDF, or multi-paper collection)
./.venv/bin/python scripts/audit_folder.py ./path/to/paper_folder --output ./out --lang en
```
```powershell
# Windows (PowerShell)
.\.venv\Scripts\python.exe scripts\audit_folder.py .\path\to\paper_folder --output .\out --lang en
```

**What `scripts/audit_folder.py` handles automatically:**
- Single PDF file, single paper folder with supplements at root or in sibling subfolders (e.g. `manuscript/paper.pdf` + `data/raw.csv` + `code/analysis.py`), single paper folder with main PDF + supplementary PDF (`paper.pdf` + `supplementary_info.pdf`), or a multi-paper collection directory (`--mode auto|single|collection`).
- Produces in `--output`:
  - `dossier.md` — 7-section peer-review dossier with exact **`Verified`** / **`Contradicted`** / **`Cannot be assessed`** claim verdicts, traceable locations, sandbox execution & dataset recomputation results, reporting gaps, runtime/cost telemetry, and verbatim evidence appendix.
  - `result.json` — Complete structured JSON output (claims, verdicts, provenance graph, forensic/statistical/dataset/re-analysis/grounding audits, token usage, estimated USD cost, and `cli_metadata`).
  - `manifest_sha256.json` — Cryptographic SHA-256 checksums of all generated outputs (plus `collection_summary.md` in multi-paper mode).
- Useful flags: `--mode auto|single|collection`, `--lang en|es`, `--max-hops 2`, `--max-claims 10`, `--no-exec` (disable sandbox execution), `--quiet`.

---

## System Architecture

```mermaid
flowchart TD
    IN["Paper Folder / PDF + Data + Code + Supp PDFs"] --> PARSE["PyMuPDF Parser<br/>(2-column order, sections, line bboxes, tables, refs, pages_text)"]
    PARSE --> DET["Concurrent Deterministic & Sandbox Stage (asyncio.gather)<br/>1. forensics.py: SHA-256, prompt injection, hidden text, dHash duplicate images<br/>2. stats_check.py: StatCheck (z, t, F, chi2), GRIM, ratios, locale decimals<br/>3. table_text_check.py & effect_size.py: prose vs tables, Cohen's d / Hedges' g / OR / RR<br/>4. data_profiler.py: CSV/TSV/multi-sheet XLSX -> N, Welch t, MWU, ANOVA, Pearson/Spearman, Fisher/Chi2<br/>5. analysis_runner.py: static code audit (data leakage, bugs) + isolated Python/Jupyter/R sandbox execution<br/>6. retraction_check.py: batched OpenAlex + targeted Crossref + disk cache"]
    DET --> EXT["Page-Tagged Claim Extraction<br/>(claim_extractor.py + verbatim quote repair)"]
    EXT --> TRACE["Concurrent Multi-Hop Citation Tracer<br/>(tracer.py + OpenAlex/arXiv + BM25 + anti-homonym filter)"]
    TRACE --> VER["Concurrent Forensic Verification + Integrated Drift<br/>(verifier.py: Verified / Contradicted / Cannot be assessed)"]
    VER --> RT["Devil's Advocate Red-Teaming<br/>(dossier_builder.py: page-tagged context only)"]
    RT --> GND["Post-LLM Grounding Anti-Hallucination<br/>(grounding.py: root PDF + external quotes + reporting gaps + file:line + resync)"]
    GND --> OUT["dossier.md + result.json + manifest_sha256.json + SQLite"]
```

### Core Capabilities Mapped to Review Quality & Traceability

1. **Data & Code Re-Analysis (`analysis_runner.py`, `data_profiler.py`, `supplement_analyzer.py`):**
   - **Automated raw-dataset recomputation:** Parses `.csv`, `.tsv`, and all sheets (up to 6) of `.xlsx`. Beyond exact `N`, missingness, mean/SD/median/min/max, and data-quality flags (duplicates, extreme outliers >5 SD, collinearity leakage `|r| >= 0.995`), automatically re-runs **Welch's t-test**, **Mann-Whitney U**, **Cohen's d / Hedges' g**, **one-way ANOVA**, **Pearson & Spearman correlations**, and **2×2 Fisher's exact / Chi-square with OR & RR**.
   - **Isolated sandbox execution:** Copies scripts and datasets into an ephemeral temporary directory, strips API keys from the child environment, blocks outbound sockets, subprocesses, and writes outside the sandbox, and executes safe `.py`, `.ipynb` (stripping Jupyter `%`/`!` magics), and `.R` (when `Rscript` is present) under strict timeouts (15s/script, 40s total). Captures real `stdout`, `stderr`, exit code, and generated files.
   - **Static scientific code audit & line-numbered LLM context:** Detects train/test **data leakage** (`fit`/`fit_transform` before `train_test_split`), manual p-value halving, hardcoded index drops, missing random seeds, and syntax errors with exact `filename:line` citations — and passes line-numbered code & supplementary PDF excerpts to the LLM verifier.
2. **Deterministic PDF Forensics & Statistical Checks (`stats_check.py`, `table_text_check.py`, `effect_size.py`, `forensics.py`, `retraction_check.py`):**
   - Recomputes `z`, `t(df)`, `F(df1, df2)`, and `χ²(df)` p-values with rounding awareness (`scipy.stats`), flags decision errors crossing `α = 0.05`, checks `X% (k/N)` fractions and strict GRIM for `n < 100`.
   - Cross-checks prose numbers/percentages/sample sizes against extracted Markdown tables (supporting both Anglo `.` and European `,` decimals) and computes effect sizes from prose AND tables (`significant_but_trivial` flag).
   - Audits PDFs for SHA-256 integrity, invisible/off-page hidden text, AI-reviewer prompt injection, dangerous PDF actions (`/JS`, `/Launch`), and perceptually duplicated figure panels (`dHash`).
   - Checks up to 60 unique DOIs per paper via batched OpenAlex queries (1–3 HTTP calls) + targeted Crossref fallback + persistent disk cache.
3. **Strict Anti-Hallucination Traceability (`grounding.py`):**
   - Every section passed to the LLM is explicitly tagged with `[p. N]` markers so models never guess page numbers.
   - Post-LLM grounding verifies: (a) root PDF quotes and pages with **numeric fidelity enforcement** (altering a number like `45.2%` -> `85.2%` fails grounding even if surrounding words match), (b) external cited paper `source_quote`s against retrieved text/abstracts, (c) `p. N` bounds inside `reporting_gaps.documented_problems`, and (d) `filename:line` ranges against real supplement line counts.
   - Any `Verified` claim with an unverified quote is flagged `[UNVERIFIED QUOTE]`, degraded to **`Cannot be assessed`**, and resynchronized across `verdicts`, `overall_fidelity_score`, and editorial `recommendation`.
4. **Honesty Under Uncertainty & Zero-Failure Guarantee:**
   - Cited claims with no resolved external source cannot self-verify -> `Cannot be assessed`.
   - Abstract-only external verifications cap confidence at `<= 0.70` and instruct `Cannot be assessed` when details are absent.
   - Image-only scanned PDFs produce a valid completed dossier marking claims `Cannot be assessed` instead of crashing.
   - If the LLM API fails completely during extraction, the pipeline degrades gracefully to a completed **deterministic-only dossier** (retaining all forensics, StatCheck, dataset recomputations, sandbox outputs, and retractions) rather than producing no review.

---

## Design Choices, Performance, and Documented Failure

### Key Design Choices
1. **Deterministic & Sandbox Re-Analysis Before LLM Verification:** Computing statistics (`SciPy`), dataset group tests, sandboxed script outputs, table-text checks, and retractions in local Python *before* calling the LLM eliminates arithmetic hallucinations, feeds authoritative ground-truth numbers into claim verification, and works at `$0` compute cost.
2. **Single-Pass Extraction + Merged Verification/Drift + Parallel Concurrency:** All Stage-1 deterministic checks run concurrently via `asyncio.gather()`, PDFs are parsed once (reusing `pages_text`), OpenAlex retraction lookups are batched (1–3 calls instead of 60), citation tracing runs concurrently across claims (up to 4), and citation drift analysis is merged directly into the verification call — cutting LLM calls per paper from ~25–35 down to ~8–14 while using `gemini-3.5-flash-lite` (~`\$0.10/1M` input tokens, ~`\$0.40/1M` output tokens).
3. **Strict Post-LLM Grounding + 3-Way Rubric Taxonomy:** All claims emit canonical `Verified`, `Contradicted`, or `Cannot be assessed` labels (with fine-grained audit tags like `OVERGENERALIZED`, `MISATTRIBUTED`, `RETRACTED` preserved alongside), backed by post-hoc verification of both root and external quotes plus `filename:line` references.

### Measured Speed & Cost Profile
- **Deterministic + Sandbox layer (observed via CLI smoke test):** ~`1.1s – 1.4s` per paper (including PDF parsing, StatCheck/GRIM, CSV statistical re-analysis via SciPy, isolated Python script execution in `0.2s`, and grounding verification) at `\$0.00` API cost.
- **Full LLM + Multi-Hop Pipeline (typical 10–15 page paper with `gemini-3.5-flash-lite`, `SCITRACE_LLM_CONCURRENCY=3`):** ~`17s – 75s` per paper (median ~`30s – 45s`), ~`30,000 – 60,000` total tokens (~`\$0.003 – \$0.010` USD estimated per paper, tracked live in `result.json -> usage` and `dossier.md -> Runtime & Cost Telemetry`).

### Documented Failure Case
- **Failure scenario (observed directly in CLI Run 2 on `raster_plot_paper.pdf`, an internal synthetic test manuscript created to probe chart-only reporting):** When a paper presents its core quantitative findings **solely inside rasterized figure images** (embedded PNG/JPEG bar/scatter charts without an accompanying numeric table or raw data supplement), or inside **borderless multi-page tables / scanned pages without OCR**, `PyMuPDF`'s text/geometry parser cannot extract numeric values encoded only in image pixels.
- **Observed behavior:** On our raster-plot test manuscript (*"Optical Imaging Study Without Tables"*, containing an embedded PNG bar chart and prose referring only to Figure 1), `table_text_check.py` found `0` tables (`0` comparisons) and `data_profiler.py` had `0` datasets. No numeric values were extracted from the chart pixels, and claims dependent on those figure values could not be independently verified or contradicted.
- **Root cause & mitigation:** We intentionally keep multimodal VLM figure inspection disabled by default (`SCITRACE_ENABLE_VISION_FIGURES=0`; an opt-in `SCITRACE_ENABLE_VISION_FIGURES=1` mode is available via `figure_auditor.py`) to preserve low per-paper latency and API cost. As a principled mitigation in default mode, SciTrace detects low-text / scanned PDFs automatically, logs missing raw data/tables in `Reporting Gaps -> Missing Information`, forbids the LLM from guessing plot numbers, and honestly labels ungrounded visual-only claims as **`Cannot be assessed`** instead of fabricating figures.

---

## Optional Interactive Web UI (FastAPI + React)

The CLI above does **not** require Node.js or the frontend. To launch the interactive PDF highlight & citation-graph workbench locally:

```bash
# Terminal 1 — Backend API (port 8000)
./.venv/bin/python -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8000

# Terminal 2 — Frontend UI (port 5173)
cd frontend && npm install && npm run dev
```

On Windows PowerShell, you can also start both via `powershell -ExecutionPolicy Bypass -File .\start_lan.ps1`.

---

## Running the Test Suite

```bash
# Linux / macOS
./.venv/bin/python -m pytest backend/tests -v

# Windows (PowerShell)
.\.venv\Scripts\python.exe -m pytest backend\tests -v
```

---

## Environment Variables Reference

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | `""` | Google AI Studio key (used automatically if `LLM_API_KEY` is blank). |
| `OPENAI_API_KEY` | `""` | OpenAI key (auto-routes to `api.openai.com/v1` + `gpt-4o-mini` / `gpt-4.1-mini` strong model if `LLM_BASE_URL` is unset). |
| `LLM_API_KEY` | `""` | Explicit key for any OpenAI-compatible provider (Gemini, OpenRouter, Groq, OpenAI). |
| `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai/` | OpenAI-compatible chat completions base URL. |
| `LLM_MODEL` | `gemini-3.5-flash-lite` | Fast primary model for extraction and source classification. |
| `LLM_STRONG_MODEL` | `gemini-3.5-flash-lite` | Model for claim verification and Devil's Advocate red-teaming. |
| `LLM_FALLBACK_MODEL` | `gemini-3.1-flash-lite` | Automatic fallback model after transient retry exhaustion. |
| `LLM_REASONING_EFFORT` | `low` (lite) / `medium` (pro) | Optional reasoning effort override (`none`, `low`, `medium`, `high`). |
| `SCITRACE_LLM_CONCURRENCY` | `3` | Global cap on concurrent LLM requests (set to `1` on strict free-tier TPM limits). |
| `MAX_HOPS` / `MAX_CLAIMS` | `2` / `10` | Multi-hop citation depth and max priority claims per paper. |
| `DATA_DIR` | `./data` | Local SQLite DB (`scitrace.db`) and disk cache directory. |
