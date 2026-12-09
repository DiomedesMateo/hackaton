# SciTrace

**SciTrace** is an automated scientific peer-review and research-integrity auditing system built for **any scientific paper folder** (PDF manuscript plus optional datasets, scripts, notebooks, or supplementary PDFs). It redoes data and code analyses where possible, traces citations to primary sources, and labels every claim as **`Verified`**, **`Contradicted`**, or **`Cannot be assessed`** with exact source locations (`paper_id`, section, page, table/figure, or `filename:line`).

---

## Tools & Capabilities

- **Data Re-Analysis (`data_profiler.py`):** Profiles `.csv`, `.tsv`, and multi-sheet `.xlsx` files (exact `N`, missingness, descriptive stats) and recomputes Welch's *t*-test, Mann-Whitney U, Cohen's *d*/Hedges' *g*, ANOVA, Pearson/Spearman correlations, 2×2 Fisher/Chi² (OR & RR), duplicates, >5 SD outliers, and collinearity (`|r| >= 0.995`).
- **Sandboxed Code Execution & Static Audit (`analysis_runner.py`, `supplement_analyzer.py`):** Audits code line-by-line (`filename:line`) for train/test data leakage, `p/2` halving, hardcoded drops, missing seeds, and syntax errors; executes safe `.py`, `.ipynb`, and `.R` scripts in an isolated temp sandbox (no network/subprocesses, stripped API keys, strict timeouts).
- **Statistical, Table & Effect-Size Checks (`stats_check.py`, `table_text_check.py`, `effect_size.py`):** Recomputes `z`, `t`, `F`, and `χ²` p-values (`scipy.stats`), checks `X% (k/N)` fractions and strict GRIM (`n < 100`), cross-checks prose vs. Markdown tables (`.` and `,` decimals), and flags statistically significant but trivial effect sizes.
- **PDF Forensics & Retractions (`forensics.py`, `retraction_check.py`, `security_ingest.py`):** SHA-256 chain of custody, hidden text & prompt-injection detection, dangerous PDF action checks (`/JS`, `/Launch`), perceptual duplicate figure detection (`dHash`), and batched OpenAlex + Crossref retraction checks (up to 60 DOIs).
- **Multi-Hop Citation Tracing & Verification (`claim_extractor.py`, `tracer.py`, `verifier.py`, `dossier_builder.py`):** 2-column PDF parsing, page-tagged (`[p. N]`) claim extraction, recursive OpenAlex/arXiv + BM25 tracing with anti-homonym filtering, integrated citation-drift timeline, abstract-only paywall guard, Devil's Advocate red-teaming, and opt-in multimodal figure auditing (`figure_auditor.py`).
- **Anti-Hallucination Grounding (`grounding.py`):** Verifies root, internal, and external quotes with numeric fidelity, validates `p. N` and `filename:line` refs, resynchronizes corrected pages/sections across dossier/JSON/appendix, and degrades unverified claims, scanned PDFs, or LLM failures to **`Cannot be assessed`**.
- **Headless Reports & Optional Web UI (`audit_folder.py`, `backend/`, `frontend/`):** Generates `dossier.md`, `result.json`, `manifest_sha256.json`, and `collection_summary.md`, plus an optional FastAPI + React workbench (PDF highlights, React Flow citation graph, batch upload, ZIP export, EN/ES, light/dark theme).

---

## Installation

Requires **Python >= 3.11** *(optional: Node.js >= 18 for the Web UI; `Rscript` to run `.R` supplements)*.

**Option A — `uv` (recommended, uses `uv.lock`):**
```bash
uv sync
```

**Option B — `pip` (`requirements.txt`):**
```bash
# Linux / macOS
python3 -m venv .venv && ./.venv/bin/python -m pip install -r requirements.txt

# Windows (PowerShell)
py -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r requirements.txt
```
*(If `.venv` was created with `uv`, use `uv sync` or `uv pip install -r requirements.txt` instead of `-m pip`.)*

**Optional Web UI:** `cd frontend && npm install`

---

## Environment Configuration (`.env`)

Copy `.env.example` to `.env` (`cp .env.example .env` on Linux/macOS, or `Copy-Item .env.example .env` on Windows) — or export variables directly in your shell:

```bash
# Gemini (recommended — fastest & lowest cost)
export GEMINI_API_KEY="AIza..."

# Or OpenAI (auto-routes when LLM_BASE_URL is unset)
export OPENAI_API_KEY="sk-..."
```

For OpenRouter, Groq, vLLM, or Ollama, uncomment `LLM_BASE_URL` and the `LLM_*MODEL` fields in `.env` and set `LLM_API_KEY`.

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | `""` | Google AI Studio key (used automatically if `LLM_API_KEY` is blank). |
| `LLM_API_KEY` | `""` | Explicit key for any OpenAI-compatible provider (`sk-` keys auto-route to OpenAI if `LLM_BASE_URL` is unset). |
| `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai/` | OpenAI-compatible endpoint URL (left commented in `.env.example` to allow Gemini/OpenAI auto-routing). |
| `LLM_MODEL` | `gemini-3.5-flash-lite` | Fast model for quote repair and source classification (`gpt-4o-mini` on OpenAI auto-route). |
| `LLM_STRONG_MODEL` | `gemini-3.5-flash-lite` | Model for extraction, verification, red-teaming, and vision (`gpt-4.1-mini` on OpenAI auto-route). |
| `LLM_FALLBACK_MODEL` | `gemini-3.1-flash-lite` | Automatic fallback model after transient retry exhaustion (`gpt-4o-mini` on OpenAI auto-route). |
| `LLM_TIMEOUT_SECONDS` | `90.0` | HTTP timeout (seconds) per LLM request. |
| `LLM_REASONING_EFFORT` | `low` | Reasoning depth (`none`, `low`, `medium`, `high`). |
| `OPENAI_API_KEY` | `""` | OpenAI key (auto-routes to `api.openai.com/v1` + OpenAI models). |
| `SCITRACE_LLM_CONCURRENCY` | `3` | Max concurrent LLM calls (lower to `1` on strict rate limits). |
| `SCITRACE_BATCH_CONCURRENCY` | `1` | Papers processed in parallel by `POST /api/reviews/batch`. |
| `SCITRACE_ENABLE_VISION_FIGURES` | `0` | Set `1` to enable opt-in multimodal figure auditing. |
| `OPENALEX_MAILTO` | `research@example.com` | Contact email for OpenAlex polite-pool headers. |
| `MAX_HOPS` | `2` | Max recursive citation hops (`1–5`). |
| `MAX_CLAIMS` | `10` | Max priority claims extracted per paper (`1–50`). |
| `DATA_DIR` | `./data` | Local folder for SQLite DB (`scitrace.db`) and disk caches. |

---

## How to Run

### 1. Headless CLI (Single Command — No Node.js Required)

Handles a single PDF, a paper folder (with nested `data/` / `code/` / supplementary PDFs), or a multi-paper collection automatically:

```bash
# Linux / macOS
./.venv/bin/python scripts/audit_folder.py ./path/to/paper_folder --output ./out --lang en

# Windows (PowerShell)
.\.venv\Scripts\python.exe scripts\audit_folder.py .\path\to\paper_folder --output .\out --lang en
```

Outputs in `--output`: `dossier.md`, `result.json`, `manifest_sha256.json` (plus `collection_summary.md` in collection mode).  
Flags: `--mode auto|single|collection`, `--lang en|es`, `--max-hops N`, `--max-claims N`, `--no-exec`, `--db <path>`, `--quiet`.

### 2. Optional Web UI (FastAPI + React)

```bash
# Terminal 1 — Backend (http://localhost:8000)
./.venv/bin/python -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8000

# Terminal 2 — Frontend (http://localhost:5173)
cd frontend && npm run dev
```
*(Windows LAN one-liner: `powershell -ExecutionPolicy Bypass -File .\start_lan.ps1`.)*

### 3. Test Suite

```bash
./.venv/bin/python -m pytest backend/tests -v
# Windows: .\.venv\Scripts\python.exe -m pytest backend\tests -v
```

---

## Design Choices, Speed/Cost & Documented Failure

### Key Design Choices
1. **Compute before prompting:** Statistics (`SciPy`), dataset tests, sandboxed scripts, table-text checks, and retractions run deterministically in Python *before* LLM verification — preventing arithmetic hallucinations at `$0` API cost.
2. **Parallelism & merged calls:** Deterministic checks run via `asyncio.gather()`, OpenAlex retractions are batched (1–3 calls instead of 60), tracing/verification run concurrently, and drift analysis is merged into verification (~9–12 LLM calls/paper).
3. **Zero-tolerance grounding:** Full-quote numeric fidelity checks, page/section resync, abstract-only paywall guards, and deterministic fallback dossiers prevent fabricated citations and ensure every paper produces a valid review.

### Measured Speed & Cost

| Layer | Typical Runtime / Paper | Tokens | Est. API Cost |
| :--- | :--- | :--- | :--- |
| Deterministic + Sandbox only | `1.1s – 1.4s` | `0` | `$0.00` |
| Full Pipeline (`gemini-3.5-flash-lite`, concurrency `3`) | `25s – 50s` *(up to ~75s with slow external PDFs)* | `30,000 – 60,000` | `$0.005 – $0.010` |

### Documented Failure Case
- **Scenario:** Quantitative findings encoded **only inside rasterized figure images** (PNG/JPEG charts with no numeric table or raw dataset) or **scanned pages without OCR**.
- **Observed behavior:** On our raster-plot test manuscript (`raster_plot_paper.pdf`, embedded PNG bar chart with no tables), `PyMuPDF` extracted `0` tables and `0` datasets, leaving figure-only claims unverifiable.
- **Root cause & mitigation:** Multimodal figure vision (`figure_auditor.py`) is off by default (`SCITRACE_ENABLE_VISION_FIGURES=0`) to keep per-paper cost under `$0.01` and avoid latency spikes. In default mode, SciTrace flags missing tables/data in `Reporting Gaps -> Missing Information`, forbids guessing plot values, and labels those claims **`Cannot be assessed`** (set `SCITRACE_ENABLE_VISION_FIGURES=1` to enable vision auditing).
