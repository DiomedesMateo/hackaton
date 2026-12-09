# SciTrace — Auditoría Científica y Revisión por Pares Asistida por IA

**SciTrace** es una plataforma local de auditoría científica y revisión por pares (*Peer Review Audit*) diseñada para analizar cualquier carpeta de manuscrito académico (PDF principal + datasets, scripts, notebooks y PDFs suplementarios opcionales, o colecciones de varios artículos). Combina modelos de lenguaje (LLMs) compatibles con la API de OpenAI con re-análisis determinista de datos y código en sandbox, verificadores estadísticos, forenses y de ciberseguridad para extraer hallazgos clave, contrastar afirmaciones contra evidencia primaria, detectar manipulaciones o inconsistencias y generar un **Review Dossier** completo con puntuación de fidelidad (*Fidelity Score*) y telemetría de tiempo y costo.

## Funciones del Programa

SciTrace divide su trabajo en un **pipeline de auditoría automatizado (Backend / CLI)** y un **entorno interactivo de inspección (Frontend)**.

### 1. Módulos de Auditoría y Análisis (Backend)

- **Extracción de Hallazgos Verificables (`claim_extractor.py`):**
  - Identifica automáticamente las afirmaciones científicas principales (*claims*) del manuscrito con contexto etiquetado `[p. N]`, cita literal exacta en su idioma original, sección y número de página, e incluye reparación automática de citas no localizadas.
  - Soporta **extracción multi-ventana (*chunking*)**: los artículos cortos se procesan en una sola llamada LLM, mientras que los manuscritos largos (`>32,000` caracteres o `>6` tablas) se dividen hasta en 3 ventanas con ancla de título y resumen, deduplicando hallazgos sin fusionar cifras distintas.

- **Rastreo de Citas y Análisis de Deriva (`tracer.py`, `drift_analyzer.py`, `graph_builder.py`):**
  - Rastrea de forma recursiva las referencias citadas vía OpenAlex y arXiv (*multi-hop tracing*) con búsqueda BM25 y filtro bilingüe anti-homónimos (bloquea fechas futuras y dominios científicos disjuntos).
  - Detecta *Citation Drift* (integrado en la llamada de verificación para ahorrar llamadas y latencia) y construye un grafo de proveniencia interactivo.

- **Verificación de Evidencia y *Grounding* Anti-Alucinaciones (`verifier.py`, `grounding.py`):**
  - Contrasta cada afirmación contra la evidencia interna del artículo, los resultados recalculados de datos/código o fuentes externas resueltas. Incluye **guarda determinista de paywall**: si una fuente externa solo dispone de *abstract* (`from_abstract_only=True`) y el LLM emite `MISATTRIBUTED`, se degrada automáticamente a `UNVERIFIABLE` (`Cannot be assessed`).
  - Verifica citas raíz, citas internas de evidencia, citas externas, rangos `p. N` y referencias `archivo:línea` (`[UNVERIFIED LOCATION]`) exigiendo **fidelidad numérica en la cita completa**. Cuando autocorrige una página desplazada, actualiza también la sección real y resincroniza `verdict.primary_page` / `verdict.primary_section` para que la tabla del dossier, `result.json` y el Apéndice coincidan siempre. Cualquier afirmación (`Verified` o `Contradicted`) con cita no verificada se degrada a `Cannot be assessed`.
  - Clasifica cada hallazgo en los 3 veredictos canónicos de rúbrica: **`Verified`**, **`Contradicted`** o **`Cannot be assessed`** (conservando en el apéndice y JSON la taxonomía detallada `SUPPORTED`, `OVERGENERALIZED`, `CONTRADICTED`, `MISATTRIBUTED`, `RETRACTED`, `UNVERIFIABLE`).

- **Verificación Determinista Tabla vs. Texto (`table_text_check.py`):**
  - Compara automáticamente valores numéricos, porcentajes, tamaños muestrales (`N`) y dirección/signo entre la prosa y las tablas Markdown extraídas del PDF, soportando punto decimal anglosajón y coma decimal europea/española (`normalize_locale_decimals`).

- **Chequeo Estadístico y Tamaño del Efecto (`stats_check.py`, `effect_size.py`):**
  - Recalcula *p-values* reportados (`z`, `t(df)`, `F(df1, df2)`, `χ²(df)`) mediante `scipy.stats` respetando redondeo, alerta errores de decisión que cruzan `α = 0.05`, verifica fracciones `X% (k/N)` y GRIM estricto (`n < 100`), y calcula tamaños del efecto (Cohen's *d*, Hedges' *g*, OR, RR, *r*) en prosa y tablas marcando resultados estadísticamente significativos pero triviales (`significant_but_trivial`).

- **Verificación de Retractaciones (`retraction_check.py`):**
  - Consulta hasta 60 DOIs únicos por manuscrito mediante búsquedas por lotes en OpenAlex (1–3 peticiones HTTP) más respaldo dirigido en Crossref (`update-to`, `updated-by`, `is-retracted-by`, `is-expression-of-concern-by`) con caché persistente en disco.

- **Re-Análisis de Datos y Ejecución de Código en Sandbox (`data_profiler.py`, `analysis_runner.py`, `supplement_analyzer.py`):**
  - Perfila archivos `.csv`, `.tsv` y `.xlsx` **multi-hoja (hasta 6 hojas)** con autodetección de delimitadores y **recalcula pruebas estadísticas directamente sobre los datos crudos**: Welch's *t*-test, Mann-Whitney U, Cohen's *d* / Hedges' *g*, ANOVA de una vía, correlaciones Pearson/Spearman, tablas de contingencia 2×2 (Fisher exact / Chi² con OR y RR), filas duplicadas, *outliers* >5 SD y colinealidad/leakage (`|r| >= 0.995`).
  - Ejecuta scripts seguros `.py`, `.ipynb` (filtrando magics `%`/`!`) y `.R` (si `Rscript` está instalado) dentro de un **sandbox temporal aislado** (sin red, sin subprocesos, sin escrituras fuera del sandbox, sin claves API en el entorno y con timeouts de 15s/script y 40s totales), además de auditar código estáticamente por número de línea (`archivo:línea`) para detectar fuga de datos (*data leakage*), `p/2`, drops *hardcoded* y semillas faltantes.

- **Auditoría Visual Multimodal de Figuras — Opcional (`figure_auditor.py`):**
  - Desactivada por defecto (`SCITRACE_ENABLE_VISION_FIGURES=0`) para preservar bajo costo y latencia; al activarla (`1`), inspecciona en una sola llamada multimodal figuras únicas buscando ejes truncados, proporciones imposibles y contradicciones texto-gráfico.

- **Generación de Dossier, *Red-Teaming* y Recomendación Editorial (`dossier_builder.py`, `report_builder.py`):**
  - Ejecuta una segunda pasada *Devil's Advocate* (*red-teaming*) + auditoría global verificada (incluyendo detección determinista de paginación bibliográfica clonada), calcula el **Fidelity Score** (0–100) y emite la recomendación editorial (*Accept*, *Minor revision*, *Major revision*, *Reject*).
  - Exporta expedientes individuales o por lotes (`.zip`) en **Markdown (`.md`)** y **JSON** con telemetría de tokens, costo estimado y manifiesto `SHA-256`.

### 2. Herramientas Forenses y de Ciberseguridad

- **Ingesta Segura y Sanitización (`security_ingest.py`):** Valida cabeceras reales de archivo (*magic bytes*), límites de tamaño/páginas, protección contra *path traversal* / *zip slip* y detección de PDFs escaneados sin texto seleccionable (generando un dossier válido `Cannot be assessed` sin fallar).
- **Detección de Texto Oculto, Acciones Peligrosas e Inyección de Prompts (`forensics.py`):** Calcula `SHA-256` del PDF y suplementos, detecta acciones embebidas (`/JS`, `/JavaScript`, `/OpenAction`, `/Launch`), texto invisible (fuentes `<2.5pt` o fuera de márgenes) y frases de *prompt injection* dirigidas a revisores IA.
- **Detección de Imágenes Duplicadas (`forensics.py`):** Analiza imágenes incrustadas mediante hashes perceptuales (`dHash` 64-bit con `Pillow` y clustering Union-Find) para alertar sobre figuras/paneles duplicados ignorando logos repetidos en ≥3 páginas.
- **Puerta Estática AST de Seguridad (`forensics.py`, `analysis_runner.py`):** Inspecciona scripts `.py`/`.ipynb`/`.R` sin ejecutarlos para detectar llamadas peligrosas (`eval`, `exec`, `subprocess`, red, `pickle.loads`, `system`) antes de permitir su ejecución en el sandbox.

### 3. Herramientas de la Interfaz Web (Frontend — Opcional)

- **Carga Individual y por Lotes (`PaperUploader`, `CollectionSummaryModal`):** Permite auditar manuscritos individuales, buscar por DOI/arXiv o procesar lotes de hasta 10 PDFs con persistencia en SQLite y exportación `.zip`.
- **Progreso en Tiempo Real (`TraceProgressBar`):** Transmite cada fase mediante *Server-Sent Events (SSE)* con *polling* REST de respaldo.
- **Visor Interactivo de PDF con Resaltado (`PdfHighlightViewer`):** Navega a la página exacta y resalta la cita literal al hacer clic en cualquier hallazgo en `ClaimsSidebar`.
- **Comparador de Evidencia, Línea de Tiempo y Grafo (`EvidenceDiffView`, `DriftTimeline`, `ProvenanceGraph`):** Contrasta cada afirmación contra su evidencia primaria, permite desbloquear fuentes bajo paywall subiendo su PDF manualmente y visualiza el árbol de citas en React Flow.
- **Soporte Multilingüe y Temas (`i18n`, `ThemeToggle`):** Interfaz en español e inglés con modo claro y oscuro.

## Stack Tecnológico

- **Backend:** Python `>=3.11` (probado en 3.14), FastAPI, Uvicorn, PyMuPDF (`pymupdf`), Pillow, SciPy, Pandas, Matplotlib, Statsmodels, Scikit-learn, OpenPyXL, `rank-bm25`, SQLite (`aiosqlite`), cliente asíncrono compatible con OpenAI API.
- **Frontend (opcional):** React 19, TypeScript, Vite (puerto `5173` con proxy `/api` → `http://127.0.0.1:8000`), Tailwind CSS v4, `@xyflow/react`, `pdfjs-dist`, SSE, `i18n` (ES/EN).
- **APIs Externas:** Proveedores LLM compatibles con OpenAI (Google AI Studio / Gemini, OpenAI, OpenRouter, Groq, Ollama/vLLM) y Crossref / OpenAlex / arXiv.

## Requisitos Previos

- **Python `>=3.11`** (requerido).
- **Node.js `>=18`** y `npm` (solo si vas a usar la interfaz web; el CLI no requiere Node.js).
- **`Rscript`** (opcional, solo para ejecutar suplementos `.R` en el sandbox).
- Una clave de API válida de un proveedor LLM (Google AI Studio / Gemini, OpenAI, OpenRouter o Groq).

## Instalación

### 1. Acceder al directorio del proyecto

```powershell
cd "<ruta\a\hackaton-main>"
```

### 2. Configurar el Backend (Python)

Las dependencias están sincronizadas en `pyproject.toml`, `uv.lock` y `requirements.txt` (**no** uses `pip install -e .`). Puedes instalarlas de dos formas:

#### Opción A: Usando `pip` estándar (lee `pyproject.toml` automáticamente)

**Windows (PowerShell):**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -c "import tomllib, subprocess, sys; deps = tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']; subprocess.check_call([sys.executable, '-m', 'pip', 'install', *deps])"
```

**Linux / macOS (Bash/Zsh):**

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -c "import tomllib, subprocess, sys; deps = tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']; subprocess.check_call([sys.executable, '-m', 'pip', 'install', *deps])"
```

#### Opción B: Usando `uv` (si lo tienes instalado)

```powershell
uv sync
```

#### Verificar que el entorno quedó listo

```powershell
.\.venv\Scripts\python.exe -c "import uvicorn, fitz, PIL, scipy, pandas, openpyxl; print('OK', uvicorn.__version__)"
```

### 3. Configurar el Frontend (opcional — solo para la Interfaz Web)

```powershell
cd frontend
npm install
cd ..
```

## Configuración del archivo `.env`

Copia `.env.example` a `.env` en la raíz del proyecto (`Copy-Item .env.example .env` en Windows o `cp .env.example .env` en Linux/macOS), o exporta las variables directamente en tu terminal.

### Ejemplo 1: Google AI Studio / Gemini (Recomendado)

Ideal por su ventana de contexto de 1M de tokens, alta velocidad y costo `< $0.01` por paper. Deja `LLM_BASE_URL` y `LLM_*MODEL` comentados para usar los valores por defecto de Gemini (`gemini-3.5-flash-lite` + respaldo `gemini-3.1-flash-lite`).

```ini
GEMINI_API_KEY=
LLM_API_KEY=TU_CLAVE_DE_GOOGLE_AI_STUDIO
# LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
# LLM_MODEL=gemini-3.5-flash-lite
# LLM_STRONG_MODEL=gemini-3.5-flash-lite
# LLM_FALLBACK_MODEL=gemini-3.1-flash-lite
LLM_TIMEOUT_SECONDS=90.0
LLM_REASONING_EFFORT=low

OPENAI_API_KEY=

SCITRACE_LLM_CONCURRENCY=3
SCITRACE_BATCH_CONCURRENCY=1
SCITRACE_ENABLE_VISION_FIGURES=0

OPENALEX_MAILTO=tu_correo@ejemplo.com
MAX_HOPS=2
MAX_CLAIMS=10
DATA_DIR=./data
```

> **Nota sobre Google AI Studio:** Si en horas pico la capa gratuita devuelve `503 Service Unavailable`, baja `SCITRACE_LLM_CONCURRENCY=1` o espera a los reintentos automáticos con *backoff* exponencial.

### Ejemplo 2: OpenAI (Auto-routing automático)

Basta con definir `OPENAI_API_KEY` (o poner una clave `sk-...` en `LLM_API_KEY`) dejando `LLM_BASE_URL` sin definir/comentado. SciTrace enruta automáticamente a `https://api.openai.com/v1` con `gpt-4o-mini` y `gpt-4.1-mini`:

```ini
OPENAI_API_KEY=sk-TU_CLAVE_DE_OPENAI_AQUI
```

### Ejemplo 3: OpenRouter (Alternativa multiproveedor)

```ini
GEMINI_API_KEY=
LLM_API_KEY=sk-or-v1-TU_CLAVE_DE_OPENROUTER_AQUI
LLM_BASE_URL=https://openrouter.ai/api/v1
LLM_MODEL=google/gemini-3.5-flash-lite
LLM_STRONG_MODEL=google/gemini-3.5-flash-lite
LLM_FALLBACK_MODEL=openai/gpt-4o-mini
LLM_TIMEOUT_SECONDS=90.0
LLM_REASONING_EFFORT=low

SCITRACE_LLM_CONCURRENCY=2
SCITRACE_BATCH_CONCURRENCY=1
OPENALEX_MAILTO=research@example.com
MAX_HOPS=2
MAX_CLAIMS=10
DATA_DIR=./data
```

> **Nota sobre créditos en OpenRouter:** Si tienes poco saldo y recibes `402`, usa `google/gemini-3.5-flash-lite` o `openai/gpt-4o-mini` también en `LLM_STRONG_MODEL` y evita modelos terminados en `:batch` o `-image`.

### Ejemplo 4: Groq (Capa gratuita rápida)

```ini
GEMINI_API_KEY=
LLM_API_KEY=gsk_TU_CLAVE_DE_GROQ_AQUI
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_MODEL=openai/gpt-oss-120b
LLM_STRONG_MODEL=openai/gpt-oss-120b
LLM_FALLBACK_MODEL=openai/gpt-oss-20b
LLM_TIMEOUT_SECONDS=90.0

SCITRACE_LLM_CONCURRENCY=1
SCITRACE_BATCH_CONCURRENCY=1
OPENALEX_MAILTO=research@example.com
MAX_HOPS=2
MAX_CLAIMS=10
DATA_DIR=./data
```

> **Importante:** Mantén `SCITRACE_LLM_CONCURRENCY=1` en la capa gratuita de Groq para evitar saturaciones `429` por límite de tokens por minuto (TPM).

### ¿Qué hace cada campo del `.env`?

| Variable | Valor por defecto | Descripción |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | `""` | Clave de API de Google AI Studio (`AIza...`). Se usa automáticamente si `LLM_API_KEY` está vacío. |
| `LLM_API_KEY` | `""` | Clave secreta para cualquier proveedor OpenAI-compatible (Gemini, OpenRouter, Groq, OpenAI). Si empieza por `sk-` (no `sk-or-`) y `LLM_BASE_URL` no está definido, enruta automáticamente a OpenAI. **Sin comillas ni espacios.** |
| `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai/` | URL base del endpoint compatible con OpenAI. En `.env.example` viene comentada para permitir auto-routing entre Gemini y OpenAI. |
| `LLM_MODEL` | `gemini-3.5-flash-lite` | Modelo rápido para reparación de citas y clasificación de fuentes (`gpt-4o-mini` en auto-routing OpenAI). |
| `LLM_STRONG_MODEL` | `gemini-3.5-flash-lite` | Modelo para extracción, verificación crítica de evidencia, *red-teaming* y visión (`gpt-4.1-mini` en auto-routing OpenAI). |
| `LLM_FALLBACK_MODEL` | `gemini-3.1-flash-lite` | Modelo de respaldo automático si el principal falla tras agotar reintentos (`429`, `503`, `402` o `404`). |
| `LLM_TIMEOUT_SECONDS` | `90.0` | Timeout HTTP en segundos para cada llamada al LLM. |
| `LLM_REASONING_EFFORT` | `low` | Nivel de razonamiento del modelo (`none`, `low`, `medium`, `high`). Se omite automáticamente si el proveedor no soporta este parámetro. |
| `OPENAI_API_KEY` | `""` | Clave de OpenAI (`sk-...`). Enruta automáticamente a `api.openai.com/v1` y modelos OpenAI si no se fijó otro `LLM_BASE_URL`. |
| `SCITRACE_LLM_CONCURRENCY` | `3` | Número máximo de peticiones simultáneas al LLM (`1` en capas gratuitas con bajo TPM; `2` o `3` en planes estándar). |
| `SCITRACE_BATCH_CONCURRENCY` | `1` | Número de artículos procesados en paralelo en `POST /api/reviews/batch`. |
| `SCITRACE_ENABLE_VISION_FIGURES` | `0` | Activa (`1`) o desactiva (`0`) la auditoría multimodal Vision sobre figuras rasterizadas (`figure_auditor.py`). |
| `OPENALEX_MAILTO` | `research@example.com` | Correo enviado en cabeceras *polite pool* de OpenAlex para mayor estabilidad en consultas de citas y retractaciones. |
| `MAX_HOPS` | `2` | Profundidad máxima de rastreo recursivo de citas (`1–5`). |
| `MAX_CLAIMS` | `10` | Número máximo de hallazgos priorizados por manuscrito (`1–50`). |
| `DATA_DIR` | `./data` | Directorio local donde se guardan `scitrace.db`, PDFs subidos y cachés en disco. |

## Ejecución del Programa

### Opción 1: Un solo comando sobre cualquier carpeta de paper (CLI — Sin navegador ni Node.js)

Audita automáticamente una carpeta de paper (con subcarpetas `data/`/`code/` y PDFs suplementarios como `supplement`, `appendix`, `cover_letter`, `erratum`, `rebuttal`, `codebook`) o una colección completa de varios artículos:

```powershell
# Windows (PowerShell) — con rutas relativas o absolutas (sin poner "." delante de C:\)
.\.venv\Scripts\python.exe scripts\audit_folder.py "<ruta\a\carpeta_del_paper>" --output "<ruta\de\salida>" --lang en

# Reporte en español
.\.venv\Scripts\python.exe scripts\audit_folder.py "<ruta\a\carpeta_del_paper>" --output "<ruta\de\salida>" --lang es

# Ejemplo con ruta absoluta en Descargas
.\.venv\Scripts\python.exe scripts\audit_folder.py "C:\Users\Usuario\Downloads\paper_audit" --output "C:\Users\Usuario\Downloads\salida_paper" --lang es
```

```bash
# Linux / macOS
./.venv/bin/python scripts/audit_folder.py "./path/to/paper_folder" --output "./out" --lang en
```

Genera en `--output`:
- `dossier.md`: Review Dossier completo de 7 secciones con veredictos **`Verified`** / **`Contradicted`** / **`Cannot be assessed`**, citas trazables, telemetría de velocidad/costo y apéndice literal.
- `result.json`: salida estructurada completa (claims, veredictos, grafo, auditorías deterministas/sandbox/grounding, `usage` con tokens y costo estimado USD, y `cli_metadata`).
- `manifest_sha256.json` (y `collection_summary.md` cuando hay múltiples papers).

Opciones útiles: `--mode auto|single|collection`, `--lang en|es`, `--max-hops 2`, `--max-claims 10`, `--no-exec` (desactiva ejecución en sandbox manteniendo auditoría estática y de datos), `--db <ruta>`, `--quiet`.

### Opción 2: Inicio rápido Web UI + Backend en un solo paso (Windows Local + Red LAN / Wi-Fi)

```powershell
powershell -ExecutionPolicy Bypass -File .\start_lan.ps1
```

Levanta el backend (`0.0.0.0:8000`) y el frontend (`0.0.0.0:5173`), mostrando la URL local (`http://localhost:5173`) y la URL de red Wi-Fi (`http://<TU_IP_LOCAL>:5173`).

### Opción 3: Inicio manual Web UI + Backend en dos terminales

**Terminal 1 — Backend (desde la raíz `hackaton-main`):**

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8000
```

**Terminal 2 — Frontend (desde `hackaton-main\frontend`):**

```powershell
cd frontend
npm run dev
```

Abre el navegador en **`http://localhost:5173`**.

## Ejecución de Pruebas

Para ejecutar las 92 pruebas unitarias y E2E con `pytest`:

```powershell
.\.venv\Scripts\python.exe -m pytest backend\tests -v
```

## Decisiones de Diseño, Rendimiento y Fallo Documentado

### Decisiones de Diseño Clave
- **Re-análisis determinista y sandbox antes del LLM (cero alucinaciones aritméticas y bajo costo):** todas las pruebas estadísticas (`StatCheck`, `GRIM`), el cruce texto–tablas, los tamaños de efecto, el perfilado y re-cálculo estadístico de datasets (`.csv`/`.tsv`/`.xlsx`), la ejecución aislada de scripts en sandbox, la auditoría forense (`SHA-256`, `dHash`, AST, *prompt injection*) y las retractaciones por lotes se ejecutan en Python en paralelo (`asyncio.gather`) antes de llamar al LLM a costo `$0`.
- **Grounding post-LLM anti-citas fabricadas y guarda de incertidumbre:** tras generar el dossier, `grounding.py` verifica fidelidad numérica en citas raíz, internas y externas, valida páginas y referencias `archivo:línea`, sincroniza página y sección corregidas entre tabla, JSON y apéndice, y degrada cualquier cita no verificada (así como `MISATTRIBUTED` basados solo en *abstract* bajo paywall) a **`Cannot be assessed`**. Ante PDFs escaneados o caídas totales del LLM, siempre produce un dossier determinista válido en lugar de fallar en blanco.
- **Local, rápido y reproducible sin infraestructura pesada:** SQLite asíncrono + caché en disco + CLI multiplataforma (`scripts/audit_folder.py`) permiten auditar cualquier carpeta con un solo comando sin Docker ni servicios externos.

### Velocidad y Costo Medidos

| Capa | Tiempo típico / paper | Tokens | Costo API estimado |
| :--- | :--- | :--- | :--- |
| Determinista + Sandbox | `1.1s – 1.4s` | `0` | `$0.00` |
| Pipeline completo (`gemini-3.5-flash-lite`, concurrencia `3`) | `25s – 50s` *(hasta ~75s con PDFs externos lentos)* | `30,000 – 60,000` | `$0.005 – $0.010` |

### Caso de Fallo Documentado (*Documented Failure*)
- **Escenario:** En manuscritos donde los resultados principales se presentan **únicamente dentro de gráficas rasterizadas** (imágenes PNG/JPEG incrustadas sin tabla numérica ni dataset adjunto) o en **páginas escaneadas sin capa OCR**, el parser basado en texto y geometría (`PyMuPDF`) no puede leer valores codificados solo en píxeles.
- **Comportamiento observado:** En nuestro manuscrito de prueba con gráfica rasterizada (*"Optical Imaging Study Without Tables"*, `raster_plot_paper.pdf`), `table_text_check.py` detectó `0` tablas y `data_profiler.py` `0` datasets; las afirmaciones dependientes de ese gráfico no pudieron confirmarse ni refutarse.
- **Causa raíz y mitigación:** Mantenemos desactivada por defecto la auditoría multimodal de figuras (`SCITRACE_ENABLE_VISION_FIGURES=0`, disponible de forma opcional vía `figure_auditor.py`) para preservar velocidad y un costo `< $0.01/paper`. Como mitigación, SciTrace detecta PDFs de baja densidad/escaneados, registra la falta de tablas/datos en `Reporting Gaps -> Missing Information`, prohíbe inferir cifras de gráficos ilegibles y etiqueta esos hallazgos honestamente como **`Cannot be assessed`**.

## Solución de Problemas Comunes

- **`Error: Multiple top-level packages discovered in a flat-layout: ['backend', 'frontend']`:** Ocurre si ejecutas `pip install -e .`. Usa `uv sync` o `pip install -r requirements.txt` indicados en la sección de instalación.
- **`No module named pip` al usar `.\.venv\Scripts\python.exe -m pip`:** Ocurre cuando `.venv` fue creado con `uv` (que no incluye `pip` por defecto). Usa `uv sync` o `uv pip install -r requirements.txt`, o habilita `pip` con `.\.venv\Scripts\python.exe -m ensurepip --upgrade`.
- **`start_lan.ps1 no está firmado digitalmente` (`UnauthorizedAccess`):** Ejecuta el script con `powershell -ExecutionPolicy Bypass -File .\start_lan.ps1` o habilita la sesión actual con `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`.
- **`"vite" no se reconoce como un comando interno o externo`:** Entra a la carpeta `frontend` y ejecuta `npm install` antes de correr `npm run dev`.
- **`Error code: 503` (Google AI Studio / Gemini):** Saturación temporal en los servidores gratuitos de Google. Espera unos segundos a que actúen los reintentos automáticos, baja `SCITRACE_LLM_CONCURRENCY=1` o usa temporalmente OpenRouter/Groq.
- **`Error code: 402 - This request requires more credits` (OpenRouter):** Tu saldo en OpenRouter no cubre la reserva de tokens del modelo configurado en `LLM_STRONG_MODEL`. Cambia a `google/gemini-3.5-flash-lite` o `openai/gpt-4o-mini`.
- **`Error code: 404 - no provider serves this model anymore` (OpenRouter):** El ID del modelo fue retirado. Consulta los modelos activos con `(Invoke-RestMethod "https://openrouter.ai/api/v1/models").data.id`.
- **`Error code: 429 - Rate limit reached` (Groq):** Normal en documentos medianos o largos bajo el plan gratuito. SciTrace espera automáticamente el tiempo solicitado por Groq y reintenta; mantén `SCITRACE_LLM_CONCURRENCY=1`.
