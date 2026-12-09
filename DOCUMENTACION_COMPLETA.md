# SciTrace — Documentación Completa del Sistema, Funciones y Herramientas

> **SciTrace** es un sistema de auditoría forense de literatura científica y revisión por pares asistida por IA. Combina **módulos deterministas** (informática forense, ciberseguridad, verificación estadística StatCheck/GRIM, perfilado exacto de datasets, detección de retractaciones y *grounding* anti-alucinación) con un **pipeline de razonamiento adversarial multi-salto** sobre LLM y una interfaz interactiva en React con estética **Laboratorio Editorial**.

---

## 1. Arquitectura General

```mermaid
flowchart TD
    UI["Frontend React + TS + Tailwind v4<br/>(Laboratorio Editorial · Claro/Oscuro · ES/EN)"]
    API["FastAPI Backend (REST + SSE)"]
    ING["Hardening de Ingesta<br/>(security_ingest.py)"]
    PARSE["Parser PDF PyMuPDF<br/>(pdf_parser.py)"]
    DET["Módulos Deterministas & Sandbox Pre-LLM (en paralelo)<br/>1. forensics.py (SHA-256, Prompt Injection, Metadatos, dHash, AST)<br/>2. stats_check.py (StatCheck p-values, GRIM, Ratios)<br/>3. table_text_check.py & effect_size.py (Texto vs Tablas, Cohen's d / OR / RR)<br/>4. data_profiler.py (CSV/TSV/XLSX multi-hoja + t-test, MWU, ANOVA, r, Fisher)<br/>5. analysis_runner.py (Auditoría estática de código + ejecución aislada en sandbox)<br/>6. retraction_check.py (OpenAlex por lotes + Crossref + caché en disco)"]
    EXT["Extracción Reasoning-First<br/>(claim_extractor.py + BBox PDF)"]
    TRACE["Rastreo Recursivo Multi-Salto<br/>(tracer.py + OpenAlex + arXiv + Anti-Homónimos)"]
    VER["Verificación Adversarial + Drift<br/>(verifier.py + drift_analyzer.py)"]
    DOSS["Dossier 7 Secciones + Red-Teaming<br/>(dossier_builder.py + supplement_analyzer.py)"]
    GND["Grounding Post-Check Anti-Alucinación<br/>(grounding.py)"]
    DB["SQLite WAL + Caché en Disco<br/>(database.py + document_cache.py)"]
    EXP["Exportación MD / JSON / ZIP con SHA-256<br/>(report_builder.py + reviews.py)"]

    UI <--> API
    API --> ING --> PARSE --> DET --> EXT --> TRACE --> VER --> DOSS --> GND --> DB
    DB --> EXP --> UI
```

### Stack Tecnológico
- **Backend (`backend/`):** Python ≥ 3.11, FastAPI, Pydantic v2, `PyMuPDF` (`fitz`), `Pillow`, `httpx` (async), `openai` (AsyncOpenAI compatible con Gemini/OpenAI/OpenRouter/local), `aiosqlite` (SQLite WAL), `sse-starlette`, `scipy`, `pandas`, `matplotlib`, `statsmodels`, `scikit-learn`, `openpyxl`, `rank-bm25`.
- **Frontend (`frontend/`):** React 19, TypeScript, Vite 6, Tailwind CSS v4, Framer Motion, `@xyflow/react` (React Flow), `pdfjs-dist`, `lucide-react`.
- **Tipografía & Temas:** `Newsreader` (titulares y citas editoriales), `Plus Jakarta Sans` (UI y lectura), `JetBrains Mono` (`tabular-nums` para métricas, hashes, DOIs y logs). Modo claro por defecto + modo oscuro sobrio con transición circular (View Transitions API) e i18n completo `ES / EN`.

---

## 2. Hardening de Ingesta y Seguridad (`backend/app/security_ingest.py`)

Se ejecuta en `POST /api/reviews`, `POST /api/reviews/batch` y `POST /api/reviews/{review_id}/claims/{claim_id}/unlock-pdf`, además de sanitizar rutas en la exportación `.zip`.

| Control | Regla / Límite | Código HTTP en rechazo |
| --- | --- | --- |
| Tamaño máximo de PDF | `MAX_PDF_BYTES = 50 MB` | `413` |
| Páginas máximas de PDF | `MAX_PDF_PAGES = 500` | `413` |
| Tamaño máximo de suplemento | `MAX_SUPPLEMENT_BYTES = 25 MB` | `413` |
| Límite de lote (Batch) | `MAX_BATCH_FILES = 10` archivos PDF | `400` |
| Whitelist de suplementos | `{.csv, .tsv, .xlsx, .json, .py, .r, .rmd, .qmd, .ipynb, .txt, .md, .m, .jl, .do, .sql, .yaml, .yml, .xml, .tex, .bib}` | `400` |
| Magic bytes PDF | Firma `b"%PDF-"` en los primeros `1024` bytes + apertura real con `PyMuPDF` | `422` |
| Magic bytes `.xlsx` | Firma ZIP `b"PK\x03\x04"` | `422` |
| Archivos de texto/código | Rechaza bytes nulos (`b"\x00"`) en los primeros `4096` bytes | `422` |
| Sanitización de nombres | `sanitize_filename()`: elimina rutas (`os.path.basename` tras normalizar `/` y `\`), elimina `..`, restringe a `[A-Za-z0-9._-]`, máximo `120` caracteres (previene *path traversal* y *zip slip*) | Automático |

---

## 3. Módulos Deterministas (Pre-LLM y Post-LLM)

Todos corren fuera del event loop (`asyncio.to_thread`) con timeouts acotados y diseño **100 % fail-safe** (ningún fallo detiene el pipeline).

### 3.1 Informática Forense y Ciberseguridad (`backend/app/forensics.py`)
Modelo: `ForensicAudit(sha256, supplementary_hashes, alerts: list[ForensicAlert], clean, summary)`.

1. **Cadena de custodia criptográfica (`hashlib.sha256`):**
   - Calcula el `SHA-256` del PDF y de cada suplemento adjunto.
   - Modo solo DOI/metadatos sin PDF → `sha256="not_applicable"`, `clean=True`.
   - Error de lectura/PDF corrupto → `sha256="unavailable"` + alerta `processing_error` (`high`).
2. **Detección de Texto Oculto y Prompt Injection (`PyMuPDF` `get_text("dict")`):**
   - `prompt_injection` (`high`): detecta patrones dirigidos a revisores IA (*"ignore previous"*, *"ignore all instructions"*, *"accept this paper"*, *"recommend accept"*, *"system prompt"*, *"disregard"*) sin importar tamaño ni color (a nivel span y página completa).
   - `hidden_text` (`medium`): bloques de `> 15` caracteres con fuente `< 2.5pt` o coordenadas `bbox` fuera de `page.rect`.
   - Texto blanco/casi blanco (`RGB >= 245`) sin patrón de inyección → severidad `low` (evita falsos positivos en encabezados sobre fondo oscuro; se omite del contexto del LLM).
3. **Forense de Metadatos y Estructura PDF:**
   - `suspicious_metadata` (`high`): detecta objetos/acciones peligrosas (`/JS`, `/JavaScript`, `/OpenAction`, `/Launch`).
   - `suspicious_metadata` (`medium`): `creator` o `producer` con software de edición gráfica (*Photoshop*, *Illustrator*, *GIMP*) con `modDate` posterior a `creationDate`.
4. **Detección de Imágenes/Paneles Duplicados (`PyMuPDF` + `Pillow`):**
   - Extrae hasta `40` imágenes con dimensiones `> 80×80px` (presupuesto `12s`, hasta `200` páginas).
   - Agrupa imágenes por similitud perceptual (**dHash 64-bit, distancia de Hamming `≤ 5` vía Union-Find**) y descarta automáticamente clústeres repetidos en `≥ 3` páginas distintas (logos, encabezados o plantillas repetidas).
   - Reporta `duplicate_image` (`medium`) cuando dos imágenes de páginas distintas comparten Hamming `≤ 5` fuera de clústeres de plantilla.
5. **Análisis Estático de Seguridad en Código (`ast`, sin ejecutar código):**
   - Soporta `.py` y celdas de código de `.ipynb` (filtrando previamente magics `%` y comandos `!` de Jupyter para evitar falsos `SyntaxError`).
   - Reporta `dangerous_code` (`high`) ante llamadas a `eval`, `exec`, `subprocess.*`, `os.system` y `pickle.loads`.
6. **Inyección controlada al LLM:** `build_llm_forensic_context()` inyecta únicamente `summary` + alertas `medium`/`high` (omite `low`).

### 3.2 Verificación Estadística Determinista (`backend/app/stats_check.py`)
Modelo: `StatisticalAudit(alerts: list[StatisticalAlert], checked_count, clean, summary)`.

1. **Recálculo de *p-values* (StatCheck):**
   - Siempre recalcula `z = <val>, p (<|<=|=|>|>=) <p_val>` mediante `math.erfc`.
   - Condicionalmente (si `scipy.stats` está instalado) recalcula `t(df)`, `F(df1, df2)` y `chi2/χ²(df)`.
   - Respeta el intervalo de redondeo del estadístico (`val ± 0.5 · 10^-d`) y el operador reportado.
   - Clasificación:
     - `pvalue_mismatch` (`high`): error de decisión estadística que cruza `α = 0.05` en dirección contraria (incluso considerando una cola `p/2`).
     - `pvalue_mismatch` (`medium`): discrepancia `> 0.01` fuera del margen de redondeo con `=` o desigualdad violada sin cruzar `0.05`.
     - `pvalue_mismatch` (`low`): coincide con prueba de una cola (`p_calc / 2`).
2. **GRIM Estricto y Ratios:**
   - `ratio_mismatch` (`high`): patrones `X% (k/N)` o `k/N (X%)` donde `k > N` o `(k/N)*100` difiere de `X` más allá de `±(0.5·10^-d + 0.1)`.
   - `grim_violation` (`high`): porcentajes ligados a `n/N` entero con `2 ≤ N < 100` (ej. `53.2% (n=10)`) que ningún entero `0 ≤ k ≤ N` puede producir tras redondeo. Ignora cambios relativos (*"increase/decrease/reduction by X%"*).
   - `impossible_percentage` (`medium`): proporciones muestrales `< 0%` o `> 100%` (ej. `112% of patients`), ignorando variaciones relativas (*"250% increase"*).
3. **Protección de rendimiento:** presupuesto de `12s`, máximo `250` páginas y `100_000` caracteres por página.

### 3.3 Perfilado Determinista y Re-Análisis Estadístico de Datasets (`backend/app/data_profiler.py`)
Modelo: `DatasetProfile(filename, row_count, column_count, columns: list[ColumnProfile], truncated, group_comparisons, correlations, contingency_tests, quality_flags, summary, error)`.

- Soporta `.csv`, `.tsv` (autodetección de delimitador `,`, `;`, `\t` con `csv.Sniffer`) y `.xlsx` multi-hoja (hasta `6` hojas vía `openpyxl`; si falta, devuelve `error="openpyxl no disponible"` sin fallar).
- Límites de seguridad: máximo `50_000` filas y `40` columnas (`truncated=True` si se excede).
- Calcula `row_count` ($N$ real), `non_null_count`, `missing_count`, `mean`/`std`/`median`/`min_val`/`max_val` para columnas numéricas (`≥ 85%` valores finitos) y `top_values` (top 5) para categóricas.
- Re-ejecuta pruebas estadísticas directamente sobre los datos crudos (`scipy.stats`): comparaciones de grupos (**Welch's t-test**, **Mann-Whitney U**, **Cohen's d / Hedges' g**, **ANOVA de una vía**), correlaciones **Pearson / Spearman**, tablas de contingencia (**Fisher exact / Chi-cuadrado** con **OR / RR**) y alertas de calidad (*filas duplicadas*, *outliers > 5 SD*, colinealidad/leakage `|r| ≥ 0.995`).
- Genera un `summary` compacto que se inyecta al LLM para contrastar las tablas y afirmaciones del paper contra el $N$ y métricas recalculadas del dataset adjunto.

### 3.4 Verificación Determinista de Retractaciones (`backend/app/retraction_check.py`)
Modelo: `RetractionAudit(checked_dois, retracted_count, concern_count, records: list[RetractionRecord], clean, summary, error)`.

- Extrae hasta `60` DOIs únicos del manuscrito y su bibliografía (priorizando el DOI propio del paper).
- Consulta asíncrona por lotes en OpenAlex (`filter=doi:d1|d2|...`, 1–3 peticiones) con caché persistente en disco (`DocumentCache`) y respaldo dirigido de Crossref (`asyncio.Semaphore(8)`):
  1. **OpenAlex:** `is_retracted == True` → `status="retracted"`.
  2. **Crossref fallback:** inspecciona `message.update-to`, `message.updated-by` y `message.relation.is-retracted-by` / `is-expression-of-concern-by` para `retraction`/`withdrawal` (`retracted`) o `expression_of_concern`.
  3. **Fail-safe:** ante timeouts o fallos de red devuelve `status="unknown"` sin interrumpir el pipeline.
- Si hay retractaciones o expresiones de preocupación, inyecta `retraction_audit.summary` al LLM, documenta el problema en `reporting_gaps.documented_problems` y escala la recomendación editorial (`Reject` / `Major revision`).

### 3.5 Grounding Post-Check Anti-Alucinación (`backend/app/grounding.py`)
Modelo: `GroundingAudit(checked_references, verified_count, autocorrected_count, unverified_count, issues: list[GroundingIssue], clean)`.

Se ejecuta **después del LLM y antes de guardar en SQLite**:
1. **Citas y páginas del PDF (raíz, evidencias internas `citations[1:]` y citas externas):**
   - Normaliza texto (minúsculas, espacios, eliminación de guiones de salto de línea `-\n`) y aplica **fidelidad numérica estricta** (alterar un valor como `45.2%` → `85.2%` falla grounding aunque coincidan las palabras).
   - Verifica `1 <= page <= total_pages` y coincidencia exacta o similitud difusa (`difflib.SequenceMatcher` + tokens `≥ 0.72`). Si una cita raíz está desplazada, autocorrige la página si existe similitud `≥ 0.78`.
   - **Tolerancia cero a citas fabricadas:** degrada a `Cannot be assessed` tanto `Verified` como `Contradicted` cuando la cita principal o de evidencia queda marcada `[UNVERIFIED QUOTE]`, resincronizando `verdicts`, `overall_fidelity_score` y `recommendation`.
2. **Sanitización inline de ubicaciones (`[UNVERIFIED LOCATION]`):**
   - Valida todas las referencias `archivo:línea` y `p. N` en `data_and_code_check`, `reporting_gaps`, `evidence_check.rationale` y `questions_for_authors`, etiquetando inline `[UNVERIFIED LOCATION]` cualquier archivo inexistente, línea o página fuera de rango antes de renderizar `dossier.md`.

---

## 4. Pipeline de Parsing, Extracción, Rastreo Multi-Salto y Razonamiento LLM

### 4.1 Parsing Estructural de PDFs (`backend/app/ingestion/pdf_parser.py`)
- Extrae bloques de texto ordenados respetando diseños de **doble columna** académica (`_sort_blocks_reading_order`).
- Detecta secciones canónicas (`Abstract`, `Introduction`, `Background`, `Methods`, `Results`, `Discussion`, `Conclusion`, `References`, `Acknowledgments`, `Appendix`) en inglés y español.
- Extrae tablas a Markdown con guardas de rendimiento (`8s` de presupuesto, máx. `35` páginas / `16` tablas y omisión en páginas con `> 1200` trazos vectoriales).
- Parsea la bibliografía (`[1]`, `1.`, `1)`, o bloques narrativos) extrayendo DOI, arXiv ID y título aproximado.
- Calcula coordenadas exactas `BoundingBox` (`locate_quote_bbox`) con coincidencia exacta y *fuzzy fallback* para subrayar pasajes en el visor PDF.
- Infiere el año del documento (`infer_document_year`) desde sellos arXiv, encabezados o referencias.

### 4.2 Análisis de Suplementos (`backend/app/ingestion/supplement_analyzer.py`)
- Lee archivos adjuntos con numeración de líneas (`archivo:línea`), construye `SupplementArtifact` y cruza valores numéricos/claims contra datos/código para poblar la sección 4 (`Data and Code Check`).

### 4.3 Cliente LLM Resiliente (`backend/app/llm/client.py`)
- Compatible con cualquier proveedor OpenAI-compatible (Gemini, OpenAI, OpenRouter, proxies locales).
- **Control de concurrencia global:** semáforo por event loop configurable por `SCITRACE_LLM_CONCURRENCY` (default `3`).
- **Backoff exponencial + Jitter + `Retry-After`:** reintentos `(2s, 4s, 8s)` con *jitter* `random.uniform(0.2, 1.0)` en `429`/`503`, respetando header `Retry-After` numérico (tope `30s`) y **fallback automático de modelo** (`strong_model` → `model` → `fallback_model`).
- **Salida estructurada auto-correctiva (`generate_structured`):** valida contra Pydantic v2 y, si falla el JSON/esquema, reenvía el error exacto al modelo hasta `max_retries=2`.
- **Temperatura determinista por defecto:** `temperature=0.0` y `reasoning_effort="low"` en modelos `lite` (configurable por `LLM_REASONING_EFFORT`).
- **Sandbox de código (`analysis_runner.py`):** audita AST (con `data_leakage` acotado por ámbito de función/módulo) y ejecuta scripts `.py`/`.ipynb`/`.R` con `cwd = target_script.parent`. Si falta una dependencia externa (`ModuleNotFoundError` / `ImportError`), clasifica el script como `skipped` (*Could Not Be Run*), nunca como `Failed`.

### 4.4 Razonamiento Adversarial y Esquemas *Reasoning-First*
- **Persona forense escéptica:** prompts en `client.py` y `verifier.py` tratan cada afirmación como *no demostrada* hasta verificar datos, métodos, tablas y fuentes.
- **Esquemas *Reasoning-First*:** `reasoning_steps: list[str]` y `critical_audit_notes` van **antes** de `claims`, `verdict`, `confidence` y `downgrades` en:
  - `ClaimExtractionResponse` (`backend/app/extraction/claim_extractor.py`)
  - `_LLMVerificationOutput` y `EvidenceVerdict` (`backend/app/verification/verifier.py`, `schemas.py`)
  - `_RedTeamAuditOutput` (`backend/app/reporting/dossier_builder.py`)
- **Checklist obligatorio de absurdos e incoherencias:** aritmética (`>100%`, $n$ inconsistente, *p-values* imposibles), contradicciones internas Abstract/Conclusiones vs. Tablas/Métodos, *spin* y saltos lógicos (correlación→causalidad, *in vitro*/murino→humanos, $p > 0.05$ vendido como efecto), fallas metodológicas (falta de grupo control, denominadores omitidos) y trazabilidad exacta de colisiones.
- **Segunda pasada *Devil's Advocate* (Red-Teaming):** `red_team_review_result()` interroga todos los claims marcados `Verified` buscando fallos ocultos en Métodos/Tablas y degrada veredictos si encuentra discrepancias reales.

### 4.5 Rastreo Recursivo Multi-Salto y Conectores (`backend/app/tracing/` y `backend/app/connectors/`)
- **Conectores externos:**
  - `OpenAlexConnector` (`openalex.py`): búsqueda por DOI, OpenAlex ID, título, trabajos referenciados y descarga de PDF Open Access (con caché en disco).
  - `ArxivConnector` (`arxiv.py`): metadatos vía API arXiv y descarga de PDF.
- **Localizador de pasajes (`passage_locator.py`):** búsqueda léxica/BM25 dentro de los PDFs trazados incluyendo tablas.
- **Clasificador probatorio (`source_classifier.py`):** clasifica cada fuente en `PRIMARY_EMPIRICAL`, `BRIDGE_CITATION`, `SECONDARY_REVIEW`, `PREPRINT` o `UNKNOWN` e identifica citas encadenadas para el siguiente salto.
- **Rastreador multi-salto (`tracer.py` + `frontier.py`):**
  - Soporta hasta `MAX_HOPS` (default `2`), detecta citas circulares (`CIRCULAR_CITATION`), paywalls (`PAYWALL_BLOCKED`), retractaciones (`RETRACTED`) y referencias no encontradas (`NOT_FOUND`).
  - Expande citas combinadas (`[3, 4]`, `[3-5]`, `(A, 2020; B, 2021)`) y recupera citas narrativas (`Szegedy et al. (2014b)`).
  - **Filtro anti-homónimos bilingüe ES/EN (`validate_citation_candidate`):** valida plausibilidad temporal (`candidate.year <= citing_year + 1`), coincidencia de autores/título y rechaza dominios científicos claramente disjuntos (ej. COVID-19/SARS-CoV-2 frente a oncología/cáncer) incluso en el primer resultado de búsqueda.
- **Constructor de grafo (`graph_builder.py`):** genera nodos y aristas directamente compatibles con React Flow (`TraceGraph`).
- **Análisis de *Citation Drift* (`drift_analyzer.py`):** reconstruye la línea temporal salto a salto (`DriftStep`: `hop`, `hedge_level` `cautious`/`moderate`/`absolute`, `distortion_note`) y clasifica `DriftSeverity` (`NONE`, `MINOR_EXAGGERATION`, `MAJOR_DISTORTION`, `REVERSAL`).
- **Veredicto e Índice de Fidelidad (`verifier.py`):** emite `SUPPORTED`, `OVERGENERALIZED`, `CONTRADICTED`, `MISATTRIBUTED`, `UNVERIFIABLE` o `RETRACTED` y calcula `overall_fidelity_score` (`0–100`).

### 4.6 Dossier de 7 Secciones, Resumen de Colección y Reportes (`backend/app/reporting/`)
- **`dossier_builder.py`:** genera el **Dossier de Revisión Científica** de 7 secciones:
  1. `Summary` (≤ 150 palabras)
  2. `Main Claims` (numerados)
  3. `Evidence Check` (veredicto estricto de rúbrica `Verified` / `Contradicted` / `Cannot be assessed` + sub-veredicto granular + citas con `paper_id`, sección, página, figura, tabla o `archivo:línea`)
  4. `Data and Code Check` (`verified`, `failed`, `could_not_be_run`)
  5. `Reporting Gaps` (`documented_problems` estrictamente separados de `missing_information`, integrando hallazgos forenses, estadísticos y de retractaciones)
  6. `Questions for the Authors`
  7. `Recommendation` (`Accept` / `Minor revision` / `Major revision` / `Reject` con nivel y porcentaje de confianza)
- **`build_collection_summary()`:** consolida múltiples expedientes (distribución de recomendaciones y veredictos, patrones recurrentes, hallazgos críticos trazables y `collection_summary.md`).
- **`report_builder.py`:** exporta reportes completos en **Markdown** (7 secciones + apéndice con `Audit Verdict`, `Drift` y `Citation Chain / Drift Timeline` Hop por Hop) y **JSON**.

### 4.7 Persistencia, Caché y Streaming (`backend/app/storage/`, `backend/app/orchestration/`)
- **SQLite WAL (`database.py`):** almacena expedientes (`reviews`) y metadatos de artículos (`papers`) con retrocompatibilidad para expedientes previos sin campos nuevos.
- **Caché en disco (`document_cache.py`):** almacena PDFs subidos/descargados y respuestas JSON de APIs externas.
- **Bus de eventos (`event_bus.py`):** transmite `TraceEvent` en tiempo real vía Server-Sent Events (SSE) con replay del historial y cierre limpio ante errores/timeouts.

---

## 5. Endpoints de la API REST y SSE

| Método y Ruta | Función |
| --- | --- |
| `GET /api/health` | Sonda de salud (`{"status": "ok", "service": "scitrace"}`). |
| `POST /api/reviews` | Inicia auditoría desde PDF (`file`), `doi` o `arxiv_id` + `supplements[]` opcionales + `language` (`es`/`en`). |
| `GET /api/reviews` | Lista los expedientes guardados en SQLite (`limit` hasta 200). |
| `GET /api/reviews/{review_id}` | Devuelve el `ReviewResult` completo (genera `dossier` de forma perezosa si falta). |
| `DELETE /api/reviews/{review_id}` | Elimina un expediente de SQLite. |
| `GET /api/reviews/{review_id}/stream` | Streaming en vivo vía **SSE** (`event: trace`) de `TraceEvent` hasta `COMPLETED` o `FAILED`. |
| `GET /api/reviews/{review_id}/pdf` | Sirve el archivo PDF original para el visor con subrayados. |
| `GET /api/reviews/{review_id}/export?format=md\|json` | Descarga el dossier y reporte completo en Markdown o JSON. |
| `POST /api/reviews/{review_id}/claims/{claim_id}/unlock-pdf` | **Human-in-the-loop:** sube el PDF de una fuente bloqueada por paywall para re-verificar un claim puntual y actualizar el grafo/dossier. |
| `POST /api/reviews/collection-summary` | Genera el resumen consolidado de toda la colección o de un subconjunto de `review_ids`. |
| `POST /api/reviews/batch` | Sube un lote de hasta `10` PDFs, valida cada uno, los procesa en cola (`SCITRACE_BATCH_CONCURRENCY`, default `1`) y genera `collection_summary` al terminar. |
| `GET /api/batches/{batch_id}` | Consulta el estado del lote (`pending`/`running`/`completed`/`failed`), progreso por archivo y resumen final. |
| `POST /api/reviews/export-zip` | Descarga `scitrace_collection_bundle.zip` en memoria (`ZIP_DEFLATED`) con `collection_summary.md`, `dossiers/dossier_<paper_id>.md` y `manifest_sha256.json` con cadena de custodia. |

---

## 6. Interfaz de Usuario (`frontend/src/`)

### Vistas y Componentes
1. **Encabezado y Navegación (`App.tsx`, `ThemeToggle.tsx`, `i18n/`):**
   - Barra fija `h-16` con isotipo animado, logotipo `SciTrace` en `Newsreader`, badge `v2.4 · Peer-Review Audit`, enlaces (`Auditoría`, `Archivo (N)`, `Metodología`), selector `ES / EN` persistido en `localStorage` (`scitrace-lang`), selector Claro/Oscuro (`scitrace-theme`) con onda circular (View Transitions API), píldora animada de **Fidelidad** y botones de exportación `MD` / `JSON`.
   - Deep-linking por URL (`?review=rev_xxx&claim=claim_2`) y **atajos de teclado** en el espacio de trabajo: `J`/`K` o `↓`/`↑` (navegar hallazgos), `E` (Evidencia), `D` (Dossier), `G` (Grafo), `P` (PDF en vista compacta).
2. **Landing, Ingesta y Lotes (`PaperUploader.tsx`):**
   - Hero editorial centrado y tarjeta de ingesta con pestañas `Subir manuscrito PDF` (soporta **1 PDF** → flujo SSE directo, o **2–10 PDFs** → flujo Batch con cola en vivo y descarga `.zip`) y `Buscar por DOI / arXiv`.
   - Panel `OPCIONES DE AUDITORÍA` (*Rastreo recursivo 2 saltos*, *Alerta de retractaciones*, *Adjuntar CSV / scripts* conectado al selector múltiple de suplementos).
   - Chips de **Casos de Referencia** (RAG 2020 `2005.11401`, Attention 2017 `1706.03762`, Demo Precargada), sección **Ejemplo de dictamen forense** comparativa y tarjetas de dossiers precargados.
3. **Archivo Local y Colecciones (`App.tsx`, `CollectionSummaryModal.tsx`):**
   - Tabla buscable de expedientes auditados con puntuación de fidelidad, fecha, eliminación, modal **Resumen de colección** (con descarga `collection_summary.md`) y botón **Exportar paquete (.zip)**.
4. **Vista de Progreso en Vivo (`TraceProgressBar.tsx` + `useTraceStream` en `api.ts`):**
   - Suscripción SSE con *polling* REST de respaldo cada `2.5s`.
   - Tarjeta editorial con `review_id`, titular en `Newsreader`, metadatos (`págs.`/`refs`), porcentaje grande con ETA segura, barra `h-2.5`, cuadrícula de 5 etapas (`01` a `05`), consola monoespaciada con badges destacados (`PARSING`, `FORENSE`, `STATS`, `DATA`, `RETRACT`, `EXTRACTING`, `TRACING`, `VERIFYING`, `GROUNDING`) y esqueleto de vista previa 3-5-4.
5. **Espacio de Trabajo Forense de 3 Columnas (con divisor arrastrable y vista compacta responsiva):**
   - **Izquierda (`ClaimsSidebar.tsx`):** lista filtrable de hallazgos (`Todos`, `Soportados`, `Mal atribuidos`, `No verificables`), badges semánticos, indicador de `DRIFT` y página.
   - **Centro (`PdfHighlightViewer.tsx`):** visor PDF con `pdfjs-dist`, auto-escalado con `ResizeObserver`, zoom, navegación de páginas y **subrayados interactivos bidireccionales** sobre los `BoundingBox` con retícula óptica en la selección activa.
   - **Derecha (3 pestañas):**
     - **Evidencia y Drift (`EvidenceDiffView.tsx` + `DriftTimeline.tsx`):** veredicto y barra de confianza, botón *Copiar dictamen*, contraste de cita en el artículo vs. fuente primaria con resaltado automático de métricas y alcances, desbloqueo de paywall subiendo PDF manual, y línea temporal salto a salto (`H2 → H1 → H0`).
     - **Dossier (`DossierView.tsx`):** banner de Recomendación editorial, tarjeta compacta **"Integridad Forense y Seguridad"** (`SHA-256` copiable, alertas forenses desplegables, *Verificación estadística* con `reportado vs calculado`, *Perfilado de datos*, *Trazabilidad Grounding* y *Retractaciones OpenAlex/Crossref*), y las 7 secciones completas + exportación MD/JSON.
     - **Grafo de citas (`ProvenanceGraph.tsx`):** DAG interactivo en React Flow (`@xyflow/react`) con auto-fit, aristas coloreadas por veredicto, popover flotante al hacer clic en cada nodo, enlace a la fuente original (DOI/arXiv/OpenAlex) y botón para subir PDF en nodos bloqueados por paywall.

---

## 7. Variables de Entorno (`backend/app/config.py` y runtime)

| Variable | Default | Propósito |
| --- | --- | --- |
| `LLM_API_KEY` | `""` | Clave API del proveedor LLM OpenAI-compatible. |
| `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai/` | Endpoint base de completions. |
| `LLM_MODEL` | `gemini-3.5-flash-lite` | Modelo rápido por defecto (o `gpt-4o-mini` si solo se exporta `OPENAI_API_KEY`). |
| `LLM_STRONG_MODEL` | `gemini-3.5-flash-lite` | Modelo de mayor razonamiento para verificación/red-team. |
| `LLM_FALLBACK_MODEL` | `gemini-3.1-flash-lite` | Modelo de respaldo tras agotar reintentos. |
| `LLM_TIMEOUT_SECONDS` | `90.0` | Timeout HTTP por llamada LLM. |
| `OPENALEX_MAILTO` | `research@example.com` | Correo para el *polite pool* de OpenAlex. |
| `MAX_HOPS` | `2` | Profundidad máxima de rastreo recursivo (`1–5`). |
| `MAX_CLAIMS` | `10` | Máximo de hallazgos extraídos por artículo (`1–50`). |
| `DATA_DIR` | `./data` | Directorio para `scitrace.db`, suplementos y caché en disco. |
| `SCITRACE_LLM_CONCURRENCY` | `3` | Límite global de llamadas concurrentes al LLM. |
| `SCITRACE_BATCH_CONCURRENCY` | `1` | Concurrencia en la cola de `POST /api/reviews/batch`. |
| `SCITRACE_ENABLE_VISION_FIGURES` | `0` | Activa (opt-in `1`) la auditoría multimodal de figuras raster en `figure_auditor.py`. |

---

## 8. Suite de Pruebas Unitarias y E2E (`backend/tests/`)

| Archivo | Cobertura |
| --- | --- |
| `test_pipeline.py` | Pipeline E2E multi-salto, SSE EventBus, rutas FastAPI (`POST/GET/DELETE /api/reviews`, `export`, `unlock-pdf`), backoff exponencial y fallback de `LLMClient`, preservación de soporte Hop 1, y filtro anti-homónimos. |
| `test_forensics.py` | PDF limpio, detección de `prompt_injection` oculto, `.ipynb` con magics `%matplotlib`/`!pip` + `eval`/`subprocess`, y modo fail-safe ante bytes corruptos. |
| `test_stats_check.py` | `z` válido con redondeo, error de decisión cruzando `0.05`, violación GRIM y ratio imposible (`12/10`), cambio relativo válido (`250% increase`) y entrada vacía. |
| `test_data_profiler.py` | CSV válido con nulos, columnas numéricas/categóricas y manejo seguro de CSV vacío/malformado. |
| `test_grounding.py` | Cita exacta, autocorrección de página desplazada (pág. 1 → pág. 3), cita inventada (`quote_not_found`) y referencia `script.py:999` fuera de rango (`line_out_of_range`). |
| `test_security_ingest.py` | Rechazo de PDF sin `%PDF-`, extensiones prohibidas (`.exe`, `.sh`, `.bat`), PDF > `50 MB` y sanitización de `../../etc/passwd`. |
| `test_retraction_check.py` | Detección mockeada desde OpenAlex (`is_retracted=True`), Crossref (`update-to`, `updated-by`, `relation.is-retracted-by`) y manejo fail-safe de timeout (`status="unknown"`). |
| `test_collection_export.py` | Validación del paquete `.zip` (`collection_summary.md`, `manifest_sha256.json` y `dossiers/dossier_*.md` sin rutas peligrosas). |
| `test_rubric_upgrades.py` | Pruebas de sandbox (ejecución, `ModuleNotFoundError`→`skipped`, `data_leakage` por ámbito), perfilado estadístico, grounding estricto (degradación de `Verified`/`Contradicted`, `[UNVERIFIED LOCATION]`), parser estructurado, clustering Hamming y CLI `audit_folder.py`. |
