# SciTrace

**SciTrace** is an automated scientific peer-review and research-integrity auditing system built to evaluate **any scientific paper folder** from any discipline. Given a manuscript PDF (plus optional datasets, scripts, Jupyter notebooks, or supplementary PDFs), it runs deterministic statistical and code re-analyses, traces citations to primary sources, and labels every claim as **`Verified`**, **`Contradicted`**, or **`Cannot be assessed`** with traceable locations (`paper_id`, section, page, table/figure, or `filename:line`).

Run it headlessly from a single CLI command or use the optional Web UI (FastAPI + React).

## Capabilities

| Stage | What it does |
| :--- | :--- |
| **Data & Code Re-Analysis** | Profiles `.csv`, `.tsv`, and multi-sheet `.xlsx` files (`data_profiler.py`) to recompute Welch's t-test, Mann-Whitney U, Cohen's d / Hedges' g, ANOVA, Pearson/Spearman, Fisher/Chi², OR/RR, duplicates, outliers (>5 SD), and collinearity (`\|r\| >= 0.995`). Executes `.py`, `.ipynb`, and `.R` scripts in an isolated sandbox (`analysis_runner.py`: no network, no subprocesses, stripped secrets, 15s/script timeout) and runs static AST checks for data leakage, `p / 2` halving, missing seeds, and syntax errors with `filename:line` citations. |
| **Stats, Tables & Effect Sizes** | Recomputes `z`, `t`, `F`, and `χ²` p-values via SciPy (`stats_check.py`) with rounding awareness, GRIM (`n < 100`), and locale decimal support; cross-checks prose against Markdown tables (`table_text_check.py`); and flags statistically significant but trivial effect sizes (`effect_size.py`). |
| **Forensics & Retractions** | SHA-256 chain of custody, magic-byte validation, hidden text, prompt-injection detection, unsafe PDF actions, and perceptual duplicate panel clustering (`dHash` + Union-Find) (`forensics.py`). Batched OpenAlex DOI checks (up to 60 DOIs in 1–3 calls) with Crossref fallback (`retraction_check.py`). |
| **Multi-Hop Tracing & Grounding** | Parses 2-column PDFs with line-level bboxes and boilerplate deduplication (`pdf_parser.py`). Traces cited claims via OpenAlex/arXiv + BM25 + anti-homonym filtering (`tracer.py`), runs adversarial verification, citation drift tracking, and Devil's Advocate red-teaming (`verifier.py`, `dossier_builder.py`), plus opt-in Vision figure auditing (`SCITRACE_ENABLE_VISION_FIGURES=1`). Post-LLM grounding (`grounding.py`) enforces full-quote numeric fidelity, syncs shifted pages/sections across all outputs, and degrades unverified claims to `Cannot be assessed`. |
| **Reports & Web UI** | Generates `dossier.md`, `result.json`, `manifest_sha256.json`, and `collection_summary.md` (multi-paper mode). Optional FastAPI + React workbench adds SSE live progress, batch uploads, SQLite archive, PDF highlights, citation graphs, and ZIP export. |

## Installation

**Prerequisites:** Python >= 3.11 (required); Node.js >= 18 (Web UI only); `Rscript` (optional, for executing `.R` scripts).

**With `uv` (recommended, uses `uv.lock`):**
```bash
uv sync
```

**With `pip`:**
```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**Frontend (optional, Web UI only):**
```bash
cd frontend && npm install
```

## Configuration (`.env`)

Copy `.env.example` to `.env` (`cp .env.example .env` / `Copy-Item .env.example .env`) or export an API key directly (OS variables override `.env`):

```bash
# Option A — Google AI Studio / Gemini (recommended, default: gemini-3.5-flash-lite)
export GEMINI_API_KEY="AIza..."

# Option B — OpenAI (auto-routes to gpt-4o-mini + gpt-4.1-mini when LLM_BASE_URL is unset)
export OPENAI_API_KEY="sk-..."
```

For other OpenAI-compatible providers (OpenRouter, Groq, vLLM, Ollama), set `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_STRONG_MODEL`, and `LLM_FALLBACK_MODEL` in `.env`.

<details>
<summary><strong>Full <code>.env.example</code> Reference (16 variables)</strong></summary>

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | `""` | Google AI Studio key (used automatically when `LLM_API_KEY` is blank). |
| `OPENAI_API_KEY` | `""` | OpenAI key (auto-routes to `api.openai.com/v1` with `gpt-4o-mini` / `gpt-4.1-mini`). |
| `LLM_API_KEY` | `""` | Key for any OpenAI-compatible provider (`sk-...` auto-routes to OpenAI if `LLM_BASE_URL` is unset). |
| `LLM_BASE_URL` | Gemini OpenAI endpoint | Chat completions base URL. Leave commented for Gemini/OpenAI auto-routing. |
| `LLM_MODEL` | `gemini-3.5-flash-lite` | Fast model for quote repair and source classification (`gpt-4o-mini` on OpenAI). |
| `LLM_STRONG_MODEL` | `gemini-3.5-flash-lite` | Model for extraction, verification, red-teaming, and opt-in vision (`gpt-4.1-mini` on OpenAI). |
| `LLM_FALLBACK_MODEL` | `gemini-3.1-flash-lite` | Backup model after retry exhaustion (`gpt-4o-mini` on OpenAI). |
| `LLM_TIMEOUT_SECONDS` | `90.0` | Per-request HTTP timeout in seconds. |
| `LLM_REASONING_EFFORT` | `low` | Reasoning depth (`none`, `low`, `medium`, `high`); omitted if unsupported. |
| `SCITRACE_LLM_CONCURRENCY` | `3` | Max concurrent LLM calls per process (set `1` on strict free tiers). |
| `SCITRACE_BATCH_CONCURRENCY` | `1` | Concurrent papers in `POST /api/reviews/batch`. |
| `SCITRACE_ENABLE_VISION_FIGURES` | `0` | Set `1` to enable opt-in multimodal figure auditing (`figure_auditor.py`). |
| `OPENALEX_MAILTO` | `research@example.com` | Polite-pool contact email for OpenAlex queries. |
| `MAX_HOPS` | `2` | Max recursive citation-tracing depth (`1–5`). |
| `MAX_CLAIMS` | `10` | Max priority claims extracted per paper (`1–50`). |
| `DATA_DIR` | `./data` | Directory for SQLite (`scitrace.db`), uploads, and disk cache. |

</details>

## Usage

### Headless CLI (recommended)

Works without Node.js on a single PDF, a paper folder (flat or nested with `data/`, `code/`, and supplementary PDFs), or a multi-paper collection:

```bash
uv run python scripts/audit_folder.py ./path/to/paper_folder --output ./out --lang en
# Or with an activated venv: python scripts/audit_folder.py ./path/to/paper_folder --output ./out --lang en
```

**Outputs:** `dossier.md`, `result.json`, `manifest_sha256.json` (plus `collection_summary.md` in collection mode).  
**Flags:** `-o/--output` (`./audit_output`), `--mode auto|single|collection`, `--lang en|es`, `--max-hops 1-5`, `--max-claims 1-50`, `--no-exec`, `--db <path>`, `--quiet`.

### Interactive Web UI (optional)

```bash
# Terminal 1 — Backend API (port 8000)
python -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8000

# Terminal 2 — Frontend (port 5173)
cd frontend && npm run dev
```

On Windows, `powershell -ExecutionPolicy Bypass -File .\start_lan.ps1` launches both servers automatically.

### Demo Data & Tests

```bash
python scripts/seed_demo_paper.py   # Optional: seed 2 offline demo reviews for the Web UI
pytest backend/tests -v             # Run the full test suite
```

## Design Choices, Speed/Cost & Documented Failure

### Key Design Choices
1. **Deterministic computation first:** Running SciPy stats, raw-dataset tests, sandboxed scripts, and retraction checks locally before calling the LLM prevents arithmetic hallucinations and runs at `$0` API cost.
2. **Parallel pipeline with minimal LLM calls:** Deterministic checks run via `asyncio.gather()`, PDFs are parsed once, OpenAlex lookups are batched, and drift analysis is merged into verification (~9–12 calls/paper).
3. **Zero-tolerance grounding & graceful degradation:** Every claim maps to `Verified`, `Contradicted`, or `Cannot be assessed`. Unverified quotes, paywalled abstract-only misattributions, scanned PDFs, and API outages degrade cleanly to `Cannot be assessed` or deterministic dossiers rather than fabricating citations or failing silently.

### Measured Speed & Cost

| Layer | Typical Runtime / Paper | Tokens | Est. API Cost |
| :--- | :--- | :--- | :--- |
| Deterministic + Sandbox only | `1.1s – 1.4s` | `0` | `$0.00` |
| Full Pipeline (`gemini-3.5-flash-lite`, concurrency `3`) | `25s – 50s` (up to ~75s with slow external PDFs) | `30,000 – 60,000` | `$0.005 – $0.010` |

Live runtime, token counts, and estimated USD cost are exported in `result.json` (`usage`) and `dossier.md`.

### Documented Failure Case
- **Failure:** Quantitative findings encoded **only inside rasterized figures** (embedded PNG/JPEG charts without tables or raw data) or **scanned pages without OCR**.
- **Observed behavior:** On a test manuscript reporting primary results solely inside an embedded PNG bar chart ("Optical Imaging Study Without Tables", `raster_plot_paper.pdf`), `PyMuPDF` extracted `0` tables and `0` datasets, leaving chart-only claims unverifiable.
- **Root cause & mitigation:** Multimodal figure auditing (`figure_auditor.py`) is kept opt-in (`SCITRACE_ENABLE_VISION_FIGURES=0` by default) to keep per-paper cost under `$0.01` and avoid latency spikes. In default mode, SciTrace logs missing tables/data under `Reporting Gaps -> Missing Information`, forbids guessing numbers from images, and labels visual-only claims as **`Cannot be assessed`**. Set `SCITRACE_ENABLE_VISION_FIGURES=1` to enable batched vision auditing when needed.
