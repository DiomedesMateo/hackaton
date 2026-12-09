# SciTrace

**SciTrace** is an automated scientific peer-review and research-integrity auditing system designed to evaluate **any scientific paper folder** from any field. Given a PDF manuscript (plus optional raw datasets, analysis scripts, Jupyter notebooks, or supplementary PDFs), SciTrace runs deterministic statistical and code re-analyses, traces citations back to their primary sources, and labels every extracted claim as **`Verified`**, **`Contradicted`**, or **`Cannot be assessed`** with exact traceable source locations (`paper_id`, section, page, table/figure, or `filename:line`).

You can run SciTrace headlessly from a single CLI command or use the optional interactive Web UI (FastAPI + React).

---

## Tools & Capabilities

### 1. Data & Code Re-Analysis
- **Raw Dataset Profiler & Statistical Re-Analyzer (`data_profiler.py`):** Parses `.csv`, `.tsv`, and multi-sheet `.xlsx` files (up to 6 sheets, 50,000 rows, 40 columns). Computes exact `N`, missingness, mean, SD, median, min/max, and top categories, and automatically recomputes **Welch's *t*-test**, **Mann-Whitney U**, **Cohen's *d* / Hedges' *g***, **one-way ANOVA**, **Pearson & Spearman correlations**, and **2×2 Fisher's exact / Chi-square (with OR & RR)**. Flags exact duplicate rows, high missingness, constant columns, extreme outliers (>5 SD), and collinearity/leakage (`|r| >= 0.995`).
- **Sandboxed Code Execution (`analysis_runner.py`):** Copies attached scripts and scientific data files (`.csv`, `.tsv`, `.xlsx`, `.parquet`, `.npy`, `.npz`, `.h5`, `.rds`, `.dta`, `.sav`, `.mat`, `.csv.gz`, etc.) into an isolated temporary directory, strips API keys/secrets from the child environment, blocks outbound sockets, subprocesses, and writes outside the sandbox, and executes `.py`, `.ipynb` (stripping Jupyter `%`/`!` magics), and `.R` (when `Rscript` is installed) under strict timeouts (15s/script, 40s total). Captures real `stdout`, `stderr`, exit code, and created files.
- **Static Scientific Code Audit (`analysis_runner.py`, `supplement_analyzer.py`):** Inspects code with line numbers (`filename:line`) to catch scope-aware train/test **data leakage** (`.fit()` / `.fit_transform()` before `train_test_split()`), manual p-value halving (`p / 2`), hardcoded row drops, missing `random_state` seeds, silent `except: pass`, dangerous calls, and syntax errors. Also indexes supplementary PDFs and text files (`.json`, `.txt`, `.md`, `.yaml`, `.xml`, `.tex`, `.bib`, `.m`, `.jl`, `.do`, `.sql`).

### 2. Statistical, Table & Effect-Size Verification
- **StatCheck & GRIM (`stats_check.py`):** Deterministically recomputes p-values for reported `z`, `t(df)`, `F(df1, df2)`, and `χ²(df)` statistics (`scipy.stats`) with rounding-interval awareness, flagging statistical decision errors crossing `α = 0.05`. Verifies explicit `X% (k/N)` fractions, strict GRIM consistency for integer `n < 100`, and impossible sample proportions (`< 0%` or `> 100%`), supporting both `.` and `,` decimal locales.
- **Table–Text Consistency (`table_text_check.py`):** Cross-checks numeric values, percentages, sample sizes (`N`), and sign/direction claims in prose sections against extracted Markdown tables.
- **Effect-Size Calculator (`effect_size.py`):** Computes Cohen's *d*, Hedges' *g*, Odds Ratios (OR), Risk Ratios (RR), and correlation magnitudes from complete parameters in prose and tables, flagging `significant_but_trivial` results (`p < 0.05` with trivial practical magnitude).

### 3. PDF Forensics & Retraction Checks
- **Digital Forensics & Security (`forensics.py`, `security_ingest.py`):** Computes SHA-256 chain of custody for PDFs and supplements, validates file magic bytes and size/page limits, detects hidden tiny/off-page text, AI-reviewer prompt-injection strings, dangerous PDF actions (`/JS`, `/JavaScript`, `/OpenAction`, `/Launch`), post-creation graphics editor metadata, and perceptually duplicated image panels across pages (`dHash` 64-bit with Union-Find template clustering).
- **Retraction & Concern Verification (`retraction_check.py`):** Checks up to 60 unique DOIs per manuscript via batched OpenAlex queries (1–3 HTTP calls) plus targeted Crossref fallback (`update-to`, `updated-by`, `is-retracted-by`, `is-expression-of-concern-by`) with persistent disk caching.

### 4. Multi-Hop Citation Tracing, Verification & Grounding
- **PDF Structural Parser (`pdf_parser.py`):** Handles 2-column reading order, EN/ES section headings, line-level bounding boxes, Markdown table extraction, bibliography parsing, boilerplate deduplication, and scanned/image-only PDF detection.
- **Claim Extraction & Multi-Hop Citation Tracer (`claim_extractor.py`, `tracer.py`, `openalex.py`, `arxiv.py`, `passage_locator.py`):** Extracts atomic claims with page-tagged (`[p. N]`) context and verbatim original-language quotes, repairs unlocated quotes, and recursively traces cited claims via OpenAlex and arXiv using BM25 passage retrieval and a bilingual anti-homonym filter (blocking future publications and disjoint domains).
- **Adversarial Verification, Citation Drift & Red-Teaming (`verifier.py`, `drift_analyzer.py`, `dossier_builder.py`):** Audits each claim against internal evidence, raw dataset/sandbox outputs, or external primary hops with integrated hop-by-hop citation drift tracking; enforces an abstract-only paywall guard (degrading abstract-only `MISATTRIBUTED` verdicts to `Cannot be assessed`); and runs a Devil's Advocate red-team pass plus grounded global manuscript audit (including cloned bibliography pagination detection).
- **Optional Multimodal Figure Auditor (`figure_auditor.py`):** Opt-in (`SCITRACE_ENABLE_VISION_FIGURES=1`) batched vision check over unique figures to flag truncated bar axes, pie/stacked totals != 100%, and plotted curves contradicting prose.
- **Post-LLM Grounding Anti-Hallucination (`grounding.py`):** Verifies root quotes, internal evidence quotes, external quotes, `p. N` bounds, and `filename:line` refs with full-quote numeric fidelity; autocorrects shifted pages and sections synchronously across the dossier table, `result.json`, and Markdown appendix; and degrades any unverified claim to `Cannot be assessed`.

### 5. Outputs, Reporting & Interactive Web Workbench
- **Headless Reports (`report_builder.py`, `audit_folder.py`):** Generates `dossier.md` (7-section peer-review dossier + telemetry + verbatim evidence appendix), `result.json`, `manifest_sha256.json`, and `collection_summary.md` (in multi-paper mode).
- **REST API & Interactive Web UI (`backend/app/routes/`, `frontend/`):** FastAPI server with SSE live progress streaming, single and batch (up to 10 PDFs) uploads, DOI/arXiv lookup, paywall PDF unlock, SQLite archive, ZIP export with SHA-256 manifest, and a React 19 + Tailwind v4 3-column workbench (PDF highlight viewer, claims sidebar, evidence diff, drift timeline, React Flow citation graph, EN/ES language toggle, light/dark theme).

---

## Installation

### Prerequisites
- **Python >= 3.11** (required)
- **Node.js >= 18 & npm** (only required if you want the optional Web UI)
- **`Rscript`** (optional — only needed to execute `.R` scripts in the sandbox; `.R` files are still statically audited without it)

### Backend Installation

#### Option 1 — `uv` (recommended, uses locked `uv.lock`)
```bash
uv sync
```

#### Option 2 — `pip` with `requirements.txt`

**Linux / macOS:**
```bash
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -r requirements.txt
```

**Windows (PowerShell):**
```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

*(Note: if `.venv` was created with `uv`, it does not include `pip` by default — use `uv sync` / `uv pip install -r requirements.txt`, or run `.\.venv\Scripts\python.exe -m ensurepip --upgrade`.)*

#### Option 3 — `pip` directly from `pyproject.toml` (do NOT run `pip install -e .`)

**Linux / macOS:**
```bash
./.venv/bin/python -c "import tomllib, subprocess, sys; deps = tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']; subprocess.check_call([sys.executable, '-m', 'pip', 'install', *deps])"
```

**Windows (PowerShell):**
```powershell
.\.venv\Scripts\python.exe -c "import tomllib, subprocess, sys; deps = tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']; subprocess.check_call([sys.executable, '-m', 'pip', 'install', *deps])"
```

### Frontend Installation (optional — Web UI only)
```bash
cd frontend
npm install
```

---

## Environment Configuration (`.env`)

SciTrace reads configuration from environment variables and from `.env` in the repository root (OS environment variables take precedence over `.env`).

### Step 1 — Create your `.env` file

**Linux / macOS:**
```bash
cp .env.example .env
```

**Windows (PowerShell):**
```powershell
Copy-Item .env.example .env
```

### Step 2 — Configure your LLM provider

**Provider A — Google AI Studio / Gemini (recommended, fastest & lowest cost):**
Set `GEMINI_API_KEY` (or `LLM_API_KEY`) in `.env` or export it:
```bash
export GEMINI_API_KEY="AIza..."
```
Leave `LLM_BASE_URL` and `LLM_MODEL` commented out to use the Gemini defaults (`gemini-3.5-flash-lite` + `gemini-3.1-flash-lite` fallback).

**Provider B — OpenAI:**
Export or set `OPENAI_API_KEY` (or put an OpenAI `sk-...` key in `LLM_API_KEY`) while leaving `LLM_BASE_URL` unset/commented:
```bash
export OPENAI_API_KEY="sk-..."
```
SciTrace automatically routes to `https://api.openai.com/v1` with `gpt-4o-mini` (primary/fallback) and `gpt-4.1-mini` (strong model).

**Provider C — Any OpenAI-compatible provider (OpenRouter, Groq, vLLM, Ollama):**
Uncomment and set `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_STRONG_MODEL`, and `LLM_FALLBACK_MODEL` in `.env`:
```dotenv
LLM_API_KEY=sk-or-v1-...
LLM_BASE_URL=https://openrouter.ai/api/v1
LLM_MODEL=google/gemini-2.5-flash-lite
LLM_STRONG_MODEL=google/gemini-2.5-flash-lite
LLM_FALLBACK_MODEL=openai/gpt-4o-mini
```
*(For local servers like `http://localhost:11434/v1` or `http://127.0.0.1:8000/v1`, `LLM_API_KEY` may be left blank.)*

### Reference: Every Field in `.env.example`

| Variable | Default | What it does |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | `""` | Google AI Studio API key. Used automatically when `LLM_API_KEY` is blank. |
| `LLM_API_KEY` | `""` | Primary API key for any OpenAI-compatible provider. If it starts with `sk-` (excluding `sk-or-`) and `LLM_BASE_URL` is unset, auto-routes to OpenAI. |
| `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai/` | Base URL of the OpenAI-compatible chat completions API. Commented out in `.env.example` so Gemini/OpenAI auto-routing works out of the box. |
| `LLM_MODEL` | `gemini-3.5-flash-lite` | Fast model used for claim quote repair and source-role classification (defaults to `gpt-4o-mini` on OpenAI auto-route). |
| `LLM_STRONG_MODEL` | `gemini-3.5-flash-lite` | Model used for claim extraction, evidence verification, red-teaming, and optional vision figure auditing (defaults to `gpt-4.1-mini` on OpenAI auto-route). |
| `LLM_FALLBACK_MODEL` | `gemini-3.1-flash-lite` | Backup model tried automatically if the primary/strong model fails after exponential backoff retries (defaults to `gpt-4o-mini` on OpenAI auto-route). |
| `LLM_TIMEOUT_SECONDS` | `90.0` | HTTP request timeout in seconds for each LLM API call. |
| `LLM_REASONING_EFFORT` | `low` | Controls model reasoning depth (`none`, `low`, `medium`, `high`). Automatically omitted if a provider rejects the parameter. |
| `OPENAI_API_KEY` | `""` | OpenAI API key. When set (and `LLM_API_KEY`/`GEMINI_API_KEY` are blank), automatically routes to `api.openai.com/v1` and OpenAI models. |
| `SCITRACE_LLM_CONCURRENCY` | `3` | Maximum simultaneous LLM API calls per process. Lower to `1` on strict free-tier rate limits. |
| `SCITRACE_BATCH_CONCURRENCY` | `1` | Number of papers processed concurrently in `POST /api/reviews/batch`. |
| `SCITRACE_ENABLE_VISION_FIGURES` | `0` | Enables (`1`) or disables (`0`) multimodal Vision auditing of embedded raster figures (`figure_auditor.py`). |
| `OPENALEX_MAILTO` | `research@example.com` | Contact email sent in OpenAlex polite-pool headers for faster, reliable metadata and retraction queries. |
| `MAX_HOPS` | `2` | Maximum recursive citation-tracing depth (`1–5`) per cited claim. |
| `MAX_CLAIMS` | `10` | Maximum priority scientific claims extracted per paper (`1–50`). |
| `DATA_DIR` | `./data` | Local directory for SQLite (`scitrace.db`), uploaded files, and disk caches (`cache/pdfs`, `cache/api`). |

---

## How to Run SciTrace

### Method 1 — Single-Command Headless CLI (recommended for auditing folders)

Works without Node.js or the Web UI. Accepts a single PDF, a paper folder (flat or nested with `data/`, `code/`, and supplementary PDFs), or a multi-paper collection directory.

**Linux / macOS:**
```bash
# Using .venv
./.venv/bin/python scripts/audit_folder.py ./path/to/paper_folder --output ./out --lang en

# Or with uv
uv run python scripts/audit_folder.py ./path/to/paper_folder --output ./out --lang en
```

**Windows (PowerShell):**
```powershell
# Using .venv
.\.venv\Scripts\python.exe scripts\audit_folder.py .\path\to\paper_folder --output .\out --lang en

# Or with uv
uv run python scripts\audit_folder.py .\path\to\paper_folder --output .\out --lang en
```

**CLI Flags:**
- `-o`, `--output <dir>` — Output directory (default: `./audit_output`). Writes `dossier.md`, `result.json`, `manifest_sha256.json`, and `collection_summary.md` (in collection mode).
- `--mode auto|single|collection` — Interpret input automatically (default), force a single paper folder, or force multi-paper collection mode.
- `--lang en|es` — Output report language (default: `en`).
- `--max-hops <1-5>` — Override `MAX_HOPS` for this run.
- `--max-claims <1-50>` — Override `MAX_CLAIMS` for this run.
- `--no-exec` — Disable sandboxed `.py`/`.ipynb`/`.R` execution (static code audit and dataset re-analysis still run).
- `--db <path>` — Custom SQLite database path (default: `<output>/scitrace_cli.db`).
- `--quiet` — Suppress per-stage progress logs and print only the final summary.

### Method 2 — Interactive Web UI + Backend API (two terminals)

**Terminal 1 — Backend API (`http://localhost:8000`):**
```bash
# Linux / macOS
./.venv/bin/python -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8000

# Windows (PowerShell)
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8000
```

**Terminal 2 — Frontend UI (`http://localhost:5173`):**
```bash
cd frontend
npm run dev
```

### Method 3 — Windows One-Command LAN Launcher (`start_lan.ps1`)

Starts both the FastAPI backend (port `8000`) and Vite frontend (port `5173`) in separate PowerShell windows and prints your local Wi-Fi/LAN URLs:
```powershell
powershell -ExecutionPolicy Bypass -File .\start_lan.ps1
```

### Method 4 — Seed Offline Demo Reviews (optional)

Populates SQLite with 2 prebuilt demo reviews and PDFs for testing the Web UI without making LLM calls:
```bash
./.venv/bin/python scripts/seed_demo_paper.py
```

### Method 5 — Run the Test Suite

```bash
# Linux / macOS
./.venv/bin/python -m pytest backend/tests -v

# Windows (PowerShell)
.\.venv\Scripts\python.exe -m pytest backend\tests -v
```

---

## Design Choices, Speed/Cost & Documented Failure

### Key Design Choices
1. **Deterministic & sandbox computation before LLM reasoning:** Computing statistics (`SciPy`), raw-dataset tests, sandboxed script outputs, table-text checks, and retractions in Python *before* calling the LLM eliminates arithmetic hallucinations, feeds verifiable ground-truth numbers into claim verification, and runs at `$0` API cost.
2. **Parallel stages & merged LLM calls:** All deterministic Stage-1 modules run concurrently via `asyncio.gather()`, PDFs are parsed once, OpenAlex retraction lookups are batched (1–3 HTTP calls instead of 60), citation tracing and verification run concurrently, and drift analysis is merged into the verification call — keeping each paper to ~9–12 LLM calls.
3. **Zero-tolerance grounding & graceful degradation:** All claims emit canonical `Verified`, `Contradicted`, or `Cannot be assessed` labels backed by post-LLM verification of root quotes, internal evidence quotes, external quotes, `p. N` bounds, and `filename:line` refs. Unverified claims, paywalled abstract-only `MISATTRIBUTED` hits, scanned PDFs, and LLM outages degrade cleanly to `Cannot be assessed` / deterministic dossiers instead of fabricating evidence or returning no review.

### Measured Speed & Cost

| Layer | Typical Runtime / Paper | Tokens | Est. API Cost |
| :--- | :--- | :--- | :--- |
| Deterministic + Sandbox only | `1.1s – 1.4s` | `0` | `$0.00` |
| Full Pipeline (`gemini-3.5-flash-lite`, concurrency `3`) | `25s – 50s` *(up to ~75s with slow external PDFs)* | `30,000 – 60,000` | `$0.005 – $0.010` |

Live runtime, token counts, and estimated USD cost are tracked in `result.json` (`usage`) and `dossier.md`.

### Documented Failure Case
- **Failure:** Quantitative findings encoded **only inside rasterized figures** (embedded PNG/JPEG bar or scatter charts with no numeric table or raw data supplement) or **scanned pages without OCR**.
- **Observed behavior:** On a test manuscript reporting its primary results solely inside an embedded PNG bar chart (*"Optical Imaging Study Without Tables"*, `raster_plot_paper.pdf`), `PyMuPDF` extracted `0` tables and `0` datasets. No numeric values could be read from chart pixels, so figure-dependent claims could neither be verified nor contradicted.
- **Root cause:** Multimodal vision inspection (`figure_auditor.py`) is intentionally off by default (`SCITRACE_ENABLE_VISION_FIGURES=0`) to keep per-paper cost under `$0.01` and avoid latency spikes on image-heavy papers.
- **Mitigation:** In default mode, SciTrace flags missing tables/raw data and low-text/scanned PDFs under `Reporting Gaps -> Missing Information`, forbids guessing values from unreadable plots, and labels visual-only claims as **`Cannot be assessed`**. Setting `SCITRACE_ENABLE_VISION_FIGURES=1` enables batched multimodal figure auditing when needed.
