# SciTrace

**SciTrace** is a domain-agnostic scientific paper auditor. Given any paper folder (PDF manuscript plus optional datasets, scripts, Jupyter notebooks, or supplementary PDFs), it redoes statistical and code analyses where possible, traces citations back to primary sources, and labels every claim as **`Verified`**, **`Contradicted`**, or **`Cannot be assessed`** with exact source locations (`paper_id`, section, page, table/figure, or `filename:line`).

---

## Quick Start

Requires **Python >= 3.11**.

### 1. Install dependencies

Using `uv` (recommended, uses `uv.lock`):
```bash
uv sync
```

Or standard `pip`:
```bash
# Linux / macOS
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt

# Windows (PowerShell)
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Set an LLM API key

Copy `.env.example` to `.env` or export a key in your shell:

```bash
# Recommended: Google AI Studio (Gemini 3.5 Flash-Lite, < $0.01/paper)
export GEMINI_API_KEY="AIza..."

# Or OpenAI (auto-routes to api.openai.com with gpt-4o-mini / gpt-4.1-mini)
export OPENAI_API_KEY="sk-..."
```

Any OpenAI-compatible provider (OpenRouter, Groq, vLLM, Ollama) also works via `LLM_API_KEY`, `LLM_BASE_URL`, and `LLM_MODEL`.

### 3. Run an audit

```bash
# Linux / macOS
./.venv/bin/python scripts/audit_folder.py ./path/to/paper_folder --output ./out

# Windows (PowerShell)
.\.venv\Scripts\python.exe scripts\audit_folder.py .\path\to\paper_folder --output .\out
```

`audit_folder.py` automatically handles a single PDF, a paper folder with nested `data/` / `code/` / supplementary PDFs, or a multi-paper collection (`--mode auto|single|collection`).

**Generated outputs in `--output`:**
- `dossier.md` — 7-section peer-review dossier with **`Verified`** / **`Contradicted`** / **`Cannot be assessed`** verdicts, traceable locations, re-analysis findings, reporting gaps, runtime/cost telemetry, and verbatim evidence appendix.
- `result.json` — Full structured output (claims, verdicts, citation graph, deterministic/sandbox/grounding audits, token usage, estimated USD cost, and `cli_metadata`).
- `manifest_sha256.json` — SHA-256 checksums for all output files (plus `collection_summary.md` in collection mode).

Useful flags: `--mode auto|single|collection`, `--lang en|es`, `--max-hops 2`, `--max-claims 10`, `--no-exec`, `--quiet`.

---

## Architecture

```mermaid
flowchart LR
    IN["Paper Folder<br/>PDF + Data + Code"] --> PARSE["PDF Parser<br/>PyMuPDF"]
    PARSE --> DET["Deterministic & Sandbox<br/>Stats · Data · Code · Forensics · DOIs"]
    DET --> EXT["Claim Extraction<br/>Page-tagged [p. N]"]
    EXT --> TRACE["Citation Tracer<br/>OpenAlex · arXiv · BM25"]
    TRACE --> VER["Adversarial Verifier<br/>+ Red-Team Pass"]
    VER --> GND["Post-LLM Grounding<br/>Quotes · Pages · file:line"]
    GND --> OUT["dossier.md<br/>result.json"]
```

| Stage | Modules | What it does |
| :--- | :--- | :--- |
| **Parsing** | `pdf_parser.py` | 2-column reading order, section detection, line-level bboxes, Markdown tables, bibliography parsing, scanned-PDF detection. |
| **Data & Code Re-Analysis** | `data_profiler.py`, `analysis_runner.py`, `supplement_analyzer.py` | Parses CSV/TSV/multi-sheet XLSX (exact `N`, missingness, Welch *t*-test, Mann-Whitney U, Cohen's *d*/Hedges' *g*, ANOVA, Pearson/Spearman, Fisher/Chi² + OR/RR, duplicates, >5 SD outliers, collinearity `\|r\| >= 0.995`). Runs static AST audits (train/test leakage, `p/2` halving, hardcoded drops, missing seeds) and executes `.py`, `.ipynb`, and `.R` scripts in an isolated temp sandbox (no network, no subprocesses, stripped secrets, 15s/script & 40s total timeout). |
| **Deterministic Forensics & Stats** | `stats_check.py`, `table_text_check.py`, `effect_size.py`, `forensics.py`, `retraction_check.py` | StatCheck (`z`, `t`, `F`, `χ²` via SciPy), strict GRIM (`n < 100`), `X% (k/N)` fractions, prose-vs-table numeric checks (`.` and `,` decimals), effect sizes (`significant_but_trivial`), SHA-256 custody, prompt injection & hidden text, perceptual duplicate images (`dHash`), and batched OpenAlex + Crossref retraction lookups (up to 60 DOIs). |
| **Multi-Hop Tracing & Verification** | `claim_extractor.py`, `tracer.py`, `verifier.py`, `dossier_builder.py` | Extracts atomic claims with verbatim original-language quotes; traces `CITED_CLAIM`s via OpenAlex/arXiv + BM25 + anti-homonym filter; verifies claims with integrated drift analysis and a Devil's Advocate red-team pass. |
| **Grounding & Uncertainty** | `grounding.py`, `pipeline.py` | Verifies root quotes, internal evidence quotes, external quotes, `p. N` bounds, and `filename:line` refs with strict numeric fidelity; autocorrects shifted pages/sections across dossier and verdicts; degrades unverified quotes and abstract-only `MISATTRIBUTED` claims to `Cannot be assessed`; falls back to a valid deterministic dossier on scanned PDFs or LLM outages. |

---

## Design Choices

1. **Compute before prompting:** All statistical recomputations, dataset group tests, sandboxed script runs, table cross-checks, and retraction lookups execute locally in Python *before* LLM verification. This prevents arithmetic hallucinations, grounds the verifier in real outputs, and costs `$0`.
2. **Parallel execution and merged calls:** Stage-1 deterministic checks run concurrently via `asyncio.gather()`, PDFs are parsed once, OpenAlex retraction lookups are batched (1–3 calls instead of 60), citation tracing and verification run concurrently, and drift analysis is merged into the verification call — keeping each paper to ~9–12 LLM calls.
3. **Zero-tolerance grounding:** Every prompt carries `[p. N]` and `filename:line` markers. Post-LLM grounding validates numeric fidelity across full quotes (changing `45.2%` to `85.2%` fails verification), drops ungrounded global findings, and degrades any unverified claim to `Cannot be assessed` rather than emitting an unsupported citation.

---

## Speed & Cost

| Layer | Typical Runtime / Paper | Tokens | Est. API Cost |
| :--- | :--- | :--- | :--- |
| Deterministic + Sandbox only | `1.1s – 1.4s` | `0` | `$0.00` |
| Full Pipeline (`gemini-3.5-flash-lite`, concurrency `3`) | `25s – 50s` *(up to ~75s with slow external PDFs)* | `30,000 – 60,000` | `$0.005 – $0.010` |

Live runtime, token counts, and estimated USD cost are recorded in `result.json` (`usage`) and `dossier.md`.

---

## Documented Failure Case

- **Failure:** Quantitative findings encoded **only inside rasterized figures** (PNG/JPEG bar or scatter plots without numeric tables or raw data) or **scanned pages without OCR**.
- **Observed behavior:** On a test manuscript reporting its main results solely in an embedded PNG bar chart (*"Optical Imaging Study Without Tables"*, `raster_plot_paper.pdf`), `PyMuPDF` extracted `0` tables and `0` datasets. None of the plotted values could be read from pixels, so claims depending on that figure could neither be verified nor contradicted.
- **Why:** Multimodal vision auditing (`figure_auditor.py`) is disabled by default (`SCITRACE_ENABLE_VISION_FIGURES=0`) to keep per-paper cost under `$0.01` and avoid latency spikes on figure-heavy manuscripts.
- **Mitigation:** In default mode, SciTrace flags missing tables/raw data and low-text/scanned PDFs under `Reporting Gaps -> Missing Information`, forbids guessing numbers from unreadable plots, and marks visual-only claims as **`Cannot be assessed`**. Setting `SCITRACE_ENABLE_VISION_FIGURES=1` enables batched multimodal figure inspection.

---

## Running Tests & Optional Web UI

```bash
# Run full test suite
./.venv/bin/python -m pytest backend/tests -v
# Windows: .\.venv\Scripts\python.exe -m pytest backend\tests -v
```

The CLI requires no frontend or Node.js. To launch the optional local web workbench (FastAPI + React):

```bash
# Terminal 1 — Backend (port 8000)
./.venv/bin/python -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8000

# Terminal 2 — Frontend (port 5173)
cd frontend && npm install && npm run dev
```

On Windows PowerShell, you can start both with `powershell -ExecutionPolicy Bypass -File .\start_lan.ps1`.

---

## Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | `""` | Google AI Studio key (used if `LLM_API_KEY` is blank). |
| `OPENAI_API_KEY` | `""` | OpenAI key (auto-routes to OpenAI + `gpt-4o-mini` / `gpt-4.1-mini`). |
| `LLM_API_KEY` | `""` | Explicit key for any OpenAI-compatible provider (keys starting with `sk-` auto-route to OpenAI when `LLM_BASE_URL` is unset). |
| `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai/` | OpenAI-compatible chat completions base URL. |
| `LLM_MODEL` / `LLM_STRONG_MODEL` | `gemini-3.5-flash-lite` | Primary and verification/red-team models. |
| `LLM_FALLBACK_MODEL` | `gemini-3.1-flash-lite` | Automatic fallback model after transient retry exhaustion. |
| `LLM_REASONING_EFFORT` | `low` | Reasoning effort (`none`, `low`, `medium`, `high`). |
| `SCITRACE_LLM_CONCURRENCY` | `3` | Max concurrent LLM calls (lower to `1` on strict rate limits). |
| `SCITRACE_ENABLE_VISION_FIGURES` | `0` | Set `1` to enable opt-in multimodal figure auditing. |
| `MAX_HOPS` / `MAX_CLAIMS` | `2` / `10` | Max citation-tracing hops and extracted claims per paper. |
| `DATA_DIR` | `./data` | Local SQLite DB and disk cache directory. |
