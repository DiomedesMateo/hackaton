import { useEffect, useRef, useState, type DragEvent, type FormEvent } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  ArrowRight,
  Check,
  Clock,
  Download,
  FileText,
  Link2,
  Loader2,
  Paperclip,
  Upload,
  X,
} from "lucide-react";
import { useLanguage } from "../i18n/LanguageContext";
import {
  createBatchReview,
  createReviewFromIdentifier,
  createReviewFromPdf,
  downloadCollectionZip,
  getBatchStatus,
  listReviews,
  type BatchStatusResponse,
  type ReviewSummary,
} from "../lib/api";

interface PaperUploaderProps {
  recentReviews: ReviewSummary[];
  onReviewStarted: (reviewId: string) => void;
  onOpenExistingReview: (reviewId: string) => void;
  onRefreshReviews: (reviews: ReviewSummary[]) => void;
}

const containerVariants = {
  hidden: { opacity: 0 },
  show: {
    opacity: 1,
    transition: {
      staggerChildren: 0.04,
      delayChildren: 0.01,
    },
  },
};

const itemVariants = {
  hidden: { opacity: 0, y: 6 },
  show: {
    opacity: 1,
    y: 0,
    transition: { duration: 0.28, ease: [0.22, 1, 0.36, 1] as const },
  },
};

function ForensicExampleSection({
  onOpenSample,
  isLoading,
}: {
  onOpenSample: () => void;
  isLoading: boolean;
}) {
  const { language, t } = useLanguage();
  const isEn = language === "en";

  return (
    <motion.section
      id="methodology-section"
      variants={itemVariants}
      className="mx-auto w-full max-w-6xl scroll-mt-20 space-y-4 pt-4"
    >
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <span className="font-mono text-[11px] font-medium uppercase tracking-[0.14em] text-[var(--cobalt)]">
            {isEn ? "FORENSIC AUDIT METHODOLOGY" : "METODOLOGÍA DE DICTAMEN FORENSE"}
          </span>
          <h2 className="mt-1 font-display text-2xl font-semibold text-[var(--text-ink)]">
            {isEn
              ? "Direct contrast between manuscript and primary source"
              : "Contraste directo entre manuscrito y fuente primaria"}
          </h2>
        </div>

        <button
          type="button"
          disabled={isLoading}
          onClick={onOpenSample}
          className="group inline-flex items-center gap-1.5 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] px-3 py-1.5 text-xs font-medium text-[var(--text-ink)] transition-colors hover:border-[var(--cobalt)] hover:text-[var(--cobalt)] disabled:opacity-50"
        >
          {isLoading ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <>
              <span>{t.sampleOpen}</span>
              <ArrowRight className="h-3.5 w-3.5 transition-transform duration-150 group-hover:translate-x-0.5" />
            </>
          )}
        </button>
      </div>

      <div className="grid grid-cols-1 divide-y divide-[var(--border-hairline)] overflow-hidden rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)] md:grid-cols-2 md:divide-x md:divide-y-0">
        <article className="flex flex-col justify-between p-5 sm:p-6">
          <div>
            <div className="flex items-center justify-between gap-2 border-b border-[var(--border-hairline)] pb-3 font-mono text-[11px]">
              <span className="font-semibold uppercase tracking-[0.1em] text-[var(--text-ink)]">
                {isEn ? "AUDITED MANUSCRIPT" : "MANUSCRITO AUDITADO"}
              </span>
              <span className="text-[var(--text-muted)]">P.02 · [12]</span>
            </div>

            <blockquote className="mt-4 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] p-4 text-[15px] leading-relaxed text-[var(--text-ink)]">
              &ldquo;
              {isEn ? (
                <>
                  Compound X reduces cardiovascular risk in{" "}
                  <mark className="rounded bg-[var(--amber-soft)] px-1 py-0.5 font-medium text-[var(--amber)]">
                    humans
                  </mark>{" "}
                  by{" "}
                  <mark className="rounded bg-[var(--cobalt-soft)] px-1 py-0.5 font-mono text-[13px] font-medium text-[var(--cobalt)]">
                    40%
                  </mark>
                  .
                </>
              ) : (
                <>
                  El compuesto X reduce el riesgo cardiovascular en{" "}
                  <mark className="rounded bg-[var(--amber-soft)] px-1 py-0.5 font-medium text-[var(--amber)]">
                    humanos
                  </mark>{" "}
                  en un{" "}
                  <mark className="rounded bg-[var(--cobalt-soft)] px-1 py-0.5 font-mono text-[13px] font-medium text-[var(--cobalt)]">
                    40%
                  </mark>
                  .
                </>
              )}
              &rdquo;
            </blockquote>
          </div>

          <div className="mt-5 flex items-center justify-between gap-3 border-t border-[var(--border-hairline)] pt-3.5">
            <div className="min-w-0">
              <span className="block font-mono text-[11px] font-semibold uppercase tracking-wider text-[var(--amber)]">
                ▲ OVERGENERALIZED · {isEn ? "POPULATION EXTRAPOLATION" : "EXTRAPOLACIÓN DE POBLACIÓN"}
              </span>
              <p className="mt-0.5 truncate text-xs text-[var(--text-muted)]">
                {t.sampleVerdictTitle}
              </p>
            </div>
            <span className="shrink-0 font-mono text-xs font-semibold tabular-nums text-[var(--amber)]">
              94%
            </span>
          </div>
        </article>

        <article className="flex flex-col justify-between p-5 sm:p-6">
          <div>
            <div className="flex items-center justify-between gap-2 border-b border-[var(--border-hairline)] pb-3 font-mono text-[11px]">
              <span className="font-semibold uppercase tracking-[0.1em] text-[var(--text-ink)]">
                {isEn ? "PRIMARY SOURCE (HOP 2)" : "FUENTE PRIMARIA (HOP 2)"}
              </span>
              <span className="text-[var(--text-muted)]">Hop 2 · 2019</span>
            </div>

            <blockquote className="mt-4 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] p-4 text-[15px] leading-relaxed text-[var(--text-ink)]">
              &ldquo;
              {isEn ? (
                <>
                  In{" "}
                  <mark className="rounded bg-[var(--amber-soft)] px-1 py-0.5 font-medium text-[var(--amber)]">
                    in vitro murine models
                  </mark>{" "}
                  (
                  <mark className="rounded bg-[var(--cobalt-soft)] px-1 py-0.5 font-mono text-[13px] font-medium text-[var(--cobalt)]">
                    N=24
                  </mark>
                  ), inflammatory markers decreased by{" "}
                  <mark className="rounded bg-[var(--emerald-soft)] px-1 py-0.5 font-mono text-[13px] font-medium text-[var(--emerald)]">
                    18%
                  </mark>{" "}
                  (
                  <mark className="rounded bg-[var(--cobalt-soft)] px-1 py-0.5 font-mono text-[13px] font-medium text-[var(--cobalt)]">
                    p=0.04
                  </mark>
                  ).
                </>
              ) : (
                <>
                  En modelos{" "}
                  <mark className="rounded bg-[var(--amber-soft)] px-1 py-0.5 font-medium text-[var(--amber)]">
                    murinos in vitro
                  </mark>{" "}
                  (
                  <mark className="rounded bg-[var(--cobalt-soft)] px-1 py-0.5 font-mono text-[13px] font-medium text-[var(--cobalt)]">
                    N=24
                  </mark>
                  ), se observó una disminución de marcadores inflamatorios del{" "}
                  <mark className="rounded bg-[var(--emerald-soft)] px-1 py-0.5 font-mono text-[13px] font-medium text-[var(--emerald)]">
                    18%
                  </mark>{" "}
                  (
                  <mark className="rounded bg-[var(--cobalt-soft)] px-1 py-0.5 font-mono text-[13px] font-medium text-[var(--cobalt)]">
                    p=0.04
                  </mark>
                  ).
                </>
              )}
              &rdquo;
            </blockquote>
          </div>

          <div className="mt-5 flex items-center justify-between gap-3 border-t border-[var(--border-hairline)] pt-3.5 font-mono text-[11px]">
            <span className="font-semibold uppercase tracking-wider text-[var(--emerald)]">
              ✓ PRIMARY EMPIRICAL · {isEn ? "VERIFIED VIA OPENALEX" : "VERIFICADO VÍA OPENALEX"}
            </span>
            <span className="text-[var(--text-muted)]">DOI · 2019</span>
          </div>
        </article>
      </div>

      <p className="text-xs leading-relaxed text-[var(--text-muted)]">{t.sampleNote}</p>
    </motion.section>
  );
}

export function PaperUploader({
  recentReviews,
  onReviewStarted,
  onOpenExistingReview,
  onRefreshReviews,
}: PaperUploaderProps) {
  const { language, t } = useLanguage();
  const isEn = language === "en";

  const [mode, setMode] = useState<"pdf" | "identifier">("pdf");
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [supplementFiles, setSupplementFiles] = useState<File[]>([]);
  const [identifier, setIdentifier] = useState("");
  const [isDragging, setIsDragging] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isLoadingDemo, setIsLoadingDemo] = useState(false);
  const [launchingArxivId, setLaunchingArxivId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [activeBatch, setActiveBatch] = useState<BatchStatusResponse | null>(null);
  const [isDownloadingBatchZip, setIsDownloadingBatchZip] = useState(false);

  useEffect(() => {
    if (!activeBatch || (activeBatch.status !== "pending" && activeBatch.status !== "running")) {
      return;
    }
    const timer = window.setInterval(async () => {
      try {
        const updated = await getBatchStatus(activeBatch.batch_id);
        setActiveBatch(updated);
        if (updated.status === "completed" || updated.status === "failed") {
          const fresh = await listReviews();
          onRefreshReviews(fresh);
        }
      } catch {
        // Keep polling on transient network error
      }
    }, 2000);
    return () => window.clearInterval(timer);
  }, [activeBatch, onRefreshReviews]);

  const [recursiveTrace, setRecursiveTrace] = useState(true);
  const [retractionAlert, setRetractionAlert] = useState(true);
  const [attachSupplements, setAttachSupplements] = useState(false);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const supplementInputRef = useRef<HTMLInputElement | null>(null);

  const demoReviews = recentReviews.filter(
    (r) => r.status === "COMPLETED" && r.review_id.startsWith("demo-")
  );

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setIsDragging(false);
    const dropped = Array.from(e.dataTransfer.files ?? []).filter((f) =>
      f.name.toLowerCase().endsWith(".pdf")
    );
    if (dropped.length > 0) {
      setSelectedFiles(dropped.slice(0, 10));
      setError(
        dropped.length > 10
          ? isEn
            ? "Maximum 10 PDFs per batch; only the first 10 were kept."
            : "Máximo 10 PDFs por lote; se conservaron los primeros 10."
          : null
      );
    } else {
      setError(
        isEn
          ? "Please drop valid PDF files (.pdf)."
          : "Arrastra uno o varios archivos PDF válidos (.pdf)."
      );
    }
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setIsSubmitting(true);

    try {
      if (mode === "pdf") {
        if (selectedFiles.length === 0) {
          setError(
            isEn
              ? "Select or drop at least one PDF manuscript to audit."
              : "Selecciona o arrastra al menos un manuscrito PDF para auditar."
          );
          setIsSubmitting(false);
          return;
        }
        if (selectedFiles.length === 1) {
          const created = await createReviewFromPdf(selectedFiles[0], {
            supplements: supplementFiles,
            language,
          });
          onReviewStarted(created.review_id);
        } else {
          const batch = await createBatchReview(selectedFiles.slice(0, 10), language);
          setActiveBatch(batch);
          setSelectedFiles([]);
        }
      } else {
        const trimmed = identifier.trim();
        if (!trimmed) {
          setError(
            isEn
              ? "Enter a DOI (e.g. 10.1038/...) or an arXiv ID (e.g. 1706.03762)."
              : "Ingresa un DOI (ej. 10.1038/...) o un arXiv ID (ej. 1706.03762)."
          );
          setIsSubmitting(false);
          return;
        }
        const looksLikeArxiv =
          /arxiv/i.test(trimmed) || /^\d{4}\.\d{4,5}(v\d+)?$/.test(trimmed);
        const created = await createReviewFromIdentifier(
          looksLikeArxiv
            ? { arxiv_id: trimmed, supplements: supplementFiles, language }
            : { doi: trimmed, supplements: supplementFiles, language }
        );
        onReviewStarted(created.review_id);
      }
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : isEn
            ? "Could not start the audit."
            : "No se pudo iniciar la auditoría."
      );
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleQuickDemo = async (targetReviewId?: string) => {
    setError(null);
    setIsLoadingDemo(true);
    try {
      const fresh = await listReviews();
      onRefreshReviews(fresh);

      if (targetReviewId) {
        onOpenExistingReview(targetReviewId);
        return;
      }

      const preferred =
        fresh.find((r) => r.review_id === "demo-drift-retraction") ??
        fresh.find((r) => r.review_id.startsWith("demo-") && r.status === "COMPLETED") ??
        fresh.find((r) => r.status === "COMPLETED");

      if (!preferred) {
        setError(
          isEn
            ? "No preloaded audits found in SQLite. Run `uv run python scripts/seed_demo_paper.py`."
            : "No hay auditorías precargadas en SQLite. Ejecuta `uv run python scripts/seed_demo_paper.py`."
        );
        return;
      }
      onOpenExistingReview(preferred.review_id);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : isEn
            ? "Could not connect to backend at /api/reviews."
            : "No se pudo conectar con el backend en /api/reviews."
      );
    } finally {
      setIsLoadingDemo(false);
    }
  };

  const handleLaunchLiveArxivDemo = async (arxivId: string) => {
    setError(null);
    setLaunchingArxivId(arxivId);
    try {
      const created = await createReviewFromIdentifier({ arxiv_id: arxivId, language });
      onReviewStarted(created.review_id);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : isEn
            ? `Could not start audit for arXiv:${arxivId}.`
            : `No se pudo iniciar la auditoría para arXiv:${arxivId}.`
      );
    } finally {
      setLaunchingArxivId(null);
    }
  };

  const showSupplementsArea = attachSupplements || supplementFiles.length > 0;

  return (
    <motion.div
      id="audit-section"
      variants={containerVariants}
      initial="hidden"
      animate="show"
      className="mx-auto w-full max-w-6xl scroll-mt-20 space-y-14"
    >
      <div className="grid grid-cols-1 items-start gap-8 lg:grid-cols-12 lg:gap-10">
        <motion.div variants={itemVariants} className="space-y-6 lg:col-span-5 lg:pt-2">
          <div>
            <span className="inline-block font-mono text-[11px] font-medium uppercase tracking-[0.14em] text-[var(--cobalt)]">
              {isEn
                ? "SCIENTIFIC VERIFICATION LAB"
                : "LABORATORIO DE VERIFICACIÓN CIENTÍFICA"}
            </span>

            <h1 className="mt-3 font-display text-3xl font-semibold tracking-[-0.03em] leading-[1.1] text-[var(--text-ink)] sm:text-4xl">
              {t.heroTitleStart} {t.heroTitleAccent} {t.heroTitleEnd}
            </h1>

            <p className="mt-3.5 text-sm leading-relaxed text-[var(--text-muted)]">
              {t.heroSubtitle}
            </p>
          </div>

          <div className="grid grid-cols-3 divide-x divide-[var(--border-hairline)] border-y border-[var(--border-hairline)] py-3.5">
            <div className="pr-3">
              <span className="block font-mono text-[10px] font-semibold text-[var(--cobalt)]">
                01
              </span>
              <span className="mt-0.5 block text-xs font-semibold text-[var(--text-ink)]">
                {isEn ? "Forensic Parse" : "Ingesta Forense"}
              </span>
              <span className="mt-0.5 block text-[11px] leading-snug text-[var(--text-muted)]">
                {isEn ? "Stats, tables & SHA-256" : "Stats, tablas y SHA-256"}
              </span>
            </div>

            <div className="px-3">
              <span className="block font-mono text-[10px] font-semibold text-[var(--cobalt)]">
                02
              </span>
              <span className="mt-0.5 block text-xs font-semibold text-[var(--text-ink)]">
                {isEn ? "Multi-Hop Trace" : "Rastreo Multi-Salto"}
              </span>
              <span className="mt-0.5 block text-[11px] leading-snug text-[var(--text-muted)]">
                {isEn ? "Primary sources & drift" : "Fuentes primarias y drift"}
              </span>
            </div>

            <div className="pl-3">
              <span className="block font-mono text-[10px] font-semibold text-[var(--cobalt)]">
                03
              </span>
              <span className="mt-0.5 block text-xs font-semibold text-[var(--text-ink)]">
                {isEn ? "Grounded Dossier" : "Dossier Verificado"}
              </span>
              <span className="mt-0.5 block text-[11px] leading-snug text-[var(--text-muted)]">
                {isEn ? "Exact page & line refs" : "Citas exactas pág./línea"}
              </span>
            </div>
          </div>

          <div className="space-y-2.5">
            <span className="block font-mono text-[10px] font-semibold uppercase tracking-[0.14em] text-[var(--text-muted)]">
              {isEn ? "REFERENCE CASES" : "CASOS DE REFERENCIA"}
            </span>

            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                disabled={isSubmitting || launchingArxivId !== null}
                onClick={() => handleLaunchLiveArxivDemo("2005.11401")}
                className="inline-flex items-center gap-1.5 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-ink)] transition-colors hover:border-[var(--cobalt)] hover:text-[var(--cobalt)] disabled:opacity-50"
              >
                {launchingArxivId === "2005.11401" && (
                  <Loader2 className="h-3 w-3 animate-spin text-[var(--cobalt)]" />
                )}
                <span>RAG 2020</span>
                <span className="font-mono text-[11px] text-[var(--text-muted)]">· 2005.11401</span>
              </button>

              <button
                type="button"
                disabled={isSubmitting || launchingArxivId !== null}
                onClick={() => handleLaunchLiveArxivDemo("1706.03762")}
                className="inline-flex items-center gap-1.5 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-ink)] transition-colors hover:border-[var(--cobalt)] hover:text-[var(--cobalt)] disabled:opacity-50"
              >
                {launchingArxivId === "1706.03762" && (
                  <Loader2 className="h-3 w-3 animate-spin text-[var(--cobalt)]" />
                )}
                <span>Attention 2017</span>
                <span className="font-mono text-[11px] text-[var(--text-muted)]">· 1706.03762</span>
              </button>

              <button
                type="button"
                disabled={isLoadingDemo}
                onClick={() => handleQuickDemo("demo-drift-retraction")}
                className="inline-flex items-center gap-1.5 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-ink)] transition-colors hover:border-[var(--cobalt)] hover:text-[var(--cobalt)] disabled:opacity-50"
              >
                {isLoadingDemo && <Loader2 className="h-3 w-3 animate-spin text-[var(--cobalt)]" />}
                <span>
                  {isEn ? "Preloaded Demo (Drift & Retraction)" : "Demo Precargada (Drift & Retractación)"}
                </span>
              </button>
            </div>
          </div>
        </motion.div>

        <motion.form
          variants={itemVariants}
          onSubmit={handleSubmit}
          className="overflow-hidden rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)] lg:col-span-7"
        >
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] px-5 py-3">
            <div
              role="tablist"
              className="inline-flex items-center rounded-md border border-[var(--border-hairline)] bg-[var(--bg-subtle)] p-0.5"
            >
              <button
                type="button"
                role="tab"
                aria-selected={mode === "pdf"}
                onClick={() => {
                  setMode("pdf");
                  setError(null);
                }}
                className={`inline-flex items-center gap-1.5 rounded px-3 py-1 text-xs font-semibold transition-colors ${
                  mode === "pdf"
                    ? "bg-[var(--bg-card)] text-[var(--text-ink)] ring-1 ring-[var(--border-hairline)]"
                    : "text-[var(--text-muted)] hover:text-[var(--text-ink)]"
                }`}
              >
                <Upload className="h-3.5 w-3.5" />
                <span>{isEn ? "Upload PDF" : "Subir PDF"}</span>
              </button>

              <button
                type="button"
                role="tab"
                aria-selected={mode === "identifier"}
                onClick={() => {
                  setMode("identifier");
                  setError(null);
                }}
                className={`inline-flex items-center gap-1.5 rounded px-3 py-1 text-xs font-semibold transition-colors ${
                  mode === "identifier"
                    ? "bg-[var(--bg-card)] text-[var(--text-ink)] ring-1 ring-[var(--border-hairline)]"
                    : "text-[var(--text-muted)] hover:text-[var(--text-ink)]"
                }`}
              >
                <Link2 className="h-3.5 w-3.5" />
                <span>DOI / arXiv</span>
              </button>
            </div>

            <span className="hidden font-mono text-[11px] text-[var(--text-muted)] sm:inline">
              OpenAlex · arXiv · Crossref
            </span>
          </div>

          <div className="space-y-4 p-5">
            <AnimatePresence mode="wait" initial={false}>
              {mode === "pdf" ? (
                <motion.div
                  key="pdf-dropzone"
                  initial={{ opacity: 0, y: 4 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, y: -4 }}
                  transition={{ duration: 0.15 }}
                  onDragOver={(e) => {
                    e.preventDefault();
                    setIsDragging(true);
                  }}
                  onDragLeave={() => setIsDragging(false)}
                  onDrop={handleDrop}
                  onClick={() => fileInputRef.current?.click()}
                  className={`calibrated-dot-grid group relative flex min-h-[208px] cursor-pointer flex-col items-center justify-center rounded-md border px-6 py-8 text-center transition-colors ${
                    isDragging
                      ? "border-[var(--cobalt)] bg-[var(--cobalt-soft)]"
                      : selectedFiles.length > 0
                        ? "border-[var(--cobalt)] bg-[var(--bg-paper)]"
                        : "border-[var(--border-strong)] bg-[var(--bg-paper)] hover:border-[var(--cobalt)]"
                  }`}
                >
                  <span
                    aria-hidden="true"
                    className="pointer-events-none absolute left-2 top-2 h-2.5 w-2.5 border-l border-t border-[var(--cobalt)]/70"
                  />
                  <span
                    aria-hidden="true"
                    className="pointer-events-none absolute right-2 top-2 h-2.5 w-2.5 border-r border-t border-[var(--cobalt)]/70"
                  />
                  <span
                    aria-hidden="true"
                    className="pointer-events-none absolute bottom-2 left-2 h-2.5 w-2.5 border-b border-l border-[var(--cobalt)]/70"
                  />
                  <span
                    aria-hidden="true"
                    className="pointer-events-none absolute bottom-2 right-2 h-2.5 w-2.5 border-b border-r border-[var(--cobalt)]/70"
                  />

                  <input
                    ref={fileInputRef}
                    type="file"
                    multiple
                    accept=".pdf,application/pdf"
                    className="hidden"
                    onChange={(e) => {
                      const picked = Array.from(e.target.files ?? []).slice(0, 10);
                      setSelectedFiles(picked);
                      setError(null);
                    }}
                  />

                  <div className="flex h-10 w-10 items-center justify-center rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] text-[var(--cobalt)]">
                    <FileText className="h-5 w-5" />
                  </div>

                  {selectedFiles.length === 1 ? (
                    <div className="mt-3 space-y-1">
                      <p className="font-mono text-xs font-semibold text-[var(--text-ink)]">
                        {selectedFiles[0].name}
                      </p>
                      <p className="font-mono text-[11px] text-[var(--text-muted)]">
                        {(selectedFiles[0].size / 1024 / 1024).toFixed(2)} MB ·{" "}
                        {isEn ? "Click to replace" : "Clic para reemplazar"}
                      </p>
                    </div>
                  ) : selectedFiles.length > 1 ? (
                    <div className="mt-3 w-full max-w-md space-y-2">
                      <p className="font-mono text-xs font-semibold text-[var(--cobalt)]">
                        {selectedFiles.length}{" "}
                        {isEn ? "PDFs selected · Batch mode" : "PDFs seleccionados · Modo lote"}
                      </p>
                      <div className="flex flex-wrap justify-center gap-x-3 gap-y-1 font-mono text-[11px] text-[var(--text-ink)]">
                        {selectedFiles.map((f, idx) => (
                          <span key={`${f.name}-${idx}`} className="inline-flex items-center gap-1">
                            <span className="max-w-[140px] truncate">{f.name}</span>
                            <button
                              type="button"
                              onClick={(ev) => {
                                ev.stopPropagation();
                                setSelectedFiles((prev) => prev.filter((_, i) => i !== idx));
                              }}
                              className="text-[var(--text-muted)] hover:text-[var(--crimson)]"
                            >
                              <X className="h-3 w-3" />
                            </button>
                          </span>
                        ))}
                      </div>
                    </div>
                  ) : (
                    <div className="mt-3 space-y-1">
                      <p className="text-sm font-semibold text-[var(--text-ink)]">
                        {isEn
                          ? "Drop 1 to 10 scientific PDFs here or click to browse"
                          : "Arrastra 1 o varios PDFs (hasta 10) aquí o haz clic para seleccionar"}
                      </p>
                      <p className="font-mono text-[11px] text-[var(--text-muted)]">
                        {isEn
                          ? "PDF ≤ 25 MB · Sections, tables, citations & exact coordinates"
                          : "PDF ≤ 25 MB · Secciones, tablas, referencias y coordenadas exactas"}
                      </p>
                    </div>
                  )}
                </motion.div>
              ) : (
                <motion.div
                  key="identifier-input"
                  initial={{ opacity: 0, y: 4 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, y: -4 }}
                  transition={{ duration: 0.15 }}
                  className="flex min-h-[208px] flex-col justify-center rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] p-5"
                >
                  <label
                    htmlFor="paper-identifier"
                    className="block font-mono text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--text-muted)]"
                  >
                    {isEn ? "Bibliographic identifier" : "Identificador bibliográfico"}
                  </label>
                  <input
                    id="paper-identifier"
                    type="text"
                    value={identifier}
                    onChange={(e) => setIdentifier(e.target.value)}
                    placeholder="10.1038/s41586-021-03819-2  /  1706.03762"
                    className="mt-2.5 w-full rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] px-3.5 py-2.5 font-mono text-sm text-[var(--text-ink)] placeholder:text-[var(--text-faint)] focus:border-[var(--cobalt)] focus:outline-none"
                  />
                  <p className="mt-2.5 text-xs leading-relaxed text-[var(--text-muted)]">
                    {isEn
                      ? "Direct resolution of metadata, retraction flags, and open-access PDF via OpenAlex and arXiv."
                      : "Resolución directa de metadatos, alertas de retractación y PDF abierto vía OpenAlex y arXiv."}
                  </p>
                </motion.div>
              )}
            </AnimatePresence>

            <input
              ref={supplementInputRef}
              type="file"
              multiple
              accept=".csv,.tsv,.xlsx,.json,.py,.r,.ipynb,.txt,.md"
              className="hidden"
              onChange={(e) => {
                const added = Array.from(e.target.files ?? []);
                if (added.length > 0) {
                  setSupplementFiles((prev) => [...prev, ...added]);
                  setAttachSupplements(true);
                }
                if (supplementInputRef.current) supplementInputRef.current.value = "";
              }}
            />

            <AnimatePresence initial={false}>
              {showSupplementsArea && (
                <motion.div
                  initial={{ opacity: 0, height: 0 }}
                  animate={{ opacity: 1, height: "auto" }}
                  exit={{ opacity: 0, height: 0 }}
                  className="overflow-hidden border-t border-[var(--border-hairline)] pt-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-xs text-[var(--text-muted)]">
                      <Paperclip className="h-3.5 w-3.5 shrink-0 text-[var(--cobalt)]" />
                      <span>{t.supplementsEmpty}</span>
                    </div>
                    <button
                      type="button"
                      onClick={() => supplementInputRef.current?.click()}
                      className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] px-2.5 py-1 font-mono text-[11px] font-medium text-[var(--text-ink)] transition-colors hover:border-[var(--cobalt)] hover:text-[var(--cobalt)]"
                    >
                      + {t.supplementsAdd}
                    </button>
                  </div>

                  {supplementFiles.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 font-mono text-[11px] text-[var(--text-ink)]">
                      {supplementFiles.map((sf, idx) => (
                        <span key={`${sf.name}-${idx}`} className="inline-flex items-center gap-1">
                          <span>{sf.name}</span>
                          <button
                            type="button"
                            onClick={() =>
                              setSupplementFiles((prev) => prev.filter((_, i) => i !== idx))
                            }
                            className="text-[var(--text-muted)] hover:text-[var(--crimson)]"
                          >
                            <X className="h-3 w-3" />
                          </button>
                        </span>
                      ))}
                    </div>
                  )}
                </motion.div>
              )}
            </AnimatePresence>

            <AnimatePresence>
              {error && (
                <motion.div
                  initial={{ opacity: 0, height: 0 }}
                  animate={{ opacity: 1, height: "auto" }}
                  exit={{ opacity: 0, height: 0 }}
                  className="overflow-hidden rounded-md border border-[var(--crimson-border)] bg-[var(--crimson-soft)] px-3.5 py-2.5 text-xs text-[var(--crimson)]"
                >
                  ✕ {error}
                </motion.div>
              )}
            </AnimatePresence>
          </div>

          <div className="border-t border-[var(--border-hairline)] bg-[var(--bg-subtle)]/55 px-5 py-4">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <label className="flex cursor-pointer items-start gap-2 text-xs text-[var(--text-ink)]">
                <button
                  type="button"
                  role="checkbox"
                  aria-checked={recursiveTrace}
                  onClick={() => setRecursiveTrace((v) => !v)}
                  className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors ${
                    recursiveTrace
                      ? "border-[var(--btn-primary-bg)] bg-[var(--btn-primary-bg)] text-white"
                      : "border-[var(--border-strong)] bg-[var(--bg-card)]"
                  }`}
                >
                  {recursiveTrace && <Check className="h-3 w-3" strokeWidth={3} />}
                </button>
                <span className="leading-snug">
                  <span className="font-medium">
                    {isEn ? "Recursive trace" : "Rastreo recursivo"}
                  </span>
                  <span className="block font-mono text-[10px] text-[var(--text-muted)]">
                    {isEn ? "2 hops · primary" : "2 saltos · primaria"}
                  </span>
                </span>
              </label>

              <label className="flex cursor-pointer items-start gap-2 text-xs text-[var(--text-ink)]">
                <button
                  type="button"
                  role="checkbox"
                  aria-checked={retractionAlert}
                  onClick={() => setRetractionAlert((v) => !v)}
                  className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors ${
                    retractionAlert
                      ? "border-[var(--btn-primary-bg)] bg-[var(--btn-primary-bg)] text-white"
                      : "border-[var(--border-strong)] bg-[var(--bg-card)]"
                  }`}
                >
                  {retractionAlert && <Check className="h-3 w-3" strokeWidth={3} />}
                </button>
                <span className="leading-snug">
                  <span className="font-medium">
                    {isEn ? "Retraction alerts" : "Retractaciones"}
                  </span>
                  <span className="block font-mono text-[10px] text-[var(--text-muted)]">
                    OpenAlex / Crossref
                  </span>
                </span>
              </label>

              <label className="flex cursor-pointer items-start gap-2 text-xs text-[var(--text-ink)]">
                <button
                  type="button"
                  role="checkbox"
                  aria-checked={showSupplementsArea}
                  onClick={() => {
                    const next = !showSupplementsArea;
                    setAttachSupplements(next);
                    if (next && supplementFiles.length === 0) {
                      supplementInputRef.current?.click();
                    }
                  }}
                  className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors ${
                    showSupplementsArea
                      ? "border-[var(--btn-primary-bg)] bg-[var(--btn-primary-bg)] text-white"
                      : "border-[var(--border-strong)] bg-[var(--bg-card)]"
                  }`}
                >
                  {showSupplementsArea && <Check className="h-3 w-3" strokeWidth={3} />}
                </button>
                <span className="leading-snug">
                  <span className="font-medium">
                    {isEn ? "Attach CSV / code" : "CSV / scripts"}
                  </span>
                  <span className="block font-mono text-[10px] text-[var(--text-muted)]">
                    {supplementFiles.length > 0
                      ? `${supplementFiles.length} ${isEn ? "attached" : "adjuntos"}`
                      : ".csv · .xlsx · .py"}
                  </span>
                </span>
              </label>
            </div>

            <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border-hairline)] pt-3.5">
              <span className="inline-flex items-center gap-1.5 font-mono text-[11px] text-[var(--text-muted)]">
                <Clock className="h-3 w-3" />
                <span>{isEn ? "Avg. run time: ~28s" : "Tiempo medio: ~28s"}</span>
              </span>

              <button
                type="submit"
                disabled={isSubmitting}
                className="group inline-flex items-center justify-center gap-2 rounded-md bg-[var(--btn-primary-bg)] px-5 py-2 text-xs font-semibold text-[var(--btn-primary-text)] transition-colors hover:bg-[var(--btn-primary-hover)] disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isSubmitting ? (
                  <>
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    <span>{t.starting}</span>
                  </>
                ) : (
                  <>
                    <span>{isEn ? "Start audit" : "Iniciar auditoría"}</span>
                    <ArrowRight className="h-3.5 w-3.5 transition-transform duration-150 group-hover:translate-x-0.5" />
                  </>
                )}
              </button>
            </div>
          </div>
        </motion.form>
      </div>

      {activeBatch && (
        <motion.section
          initial={{ opacity: 0, y: 6 }}
          animate={{ opacity: 1, y: 0 }}
          className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)] p-5"
        >
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-3">
            <div>
              <span className="font-mono text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--cobalt)]">
                {isEn ? "COLLECTION BATCH QUEUE" : "COLA DE AUDITORÍA DE COLECCIÓN"} ·{" "}
                {activeBatch.batch_id}
              </span>
              <p className="mt-0.5 font-mono text-xs text-[var(--text-muted)]">
                {activeBatch.completed_files}/{activeBatch.total_files}{" "}
                {isEn ? "completed" : "completados"}
                {activeBatch.failed_files > 0
                  ? ` · ${activeBatch.failed_files} ${isEn ? "failed" : "con error"}`
                  : ""}
              </p>
            </div>

            <div className="flex items-center gap-2">
              {activeBatch.completed_files > 0 &&
                (activeBatch.status === "completed" || activeBatch.status === "failed") && (
                  <button
                    type="button"
                    disabled={isDownloadingBatchZip}
                    onClick={async () => {
                      setIsDownloadingBatchZip(true);
                      try {
                        const ids = activeBatch.files
                          .filter((f) => f.status === "completed" && f.review_id)
                          .map((f) => f.review_id as string);
                        await downloadCollectionZip({ review_ids: ids, language });
                      } catch (err) {
                        setError(
                          err instanceof Error
                            ? err.message
                            : isEn
                              ? "Could not download the .zip bundle."
                              : "No se pudo descargar el paquete .zip."
                        );
                      } finally {
                        setIsDownloadingBatchZip(false);
                      }
                    }}
                    className="inline-flex items-center gap-1.5 rounded-md bg-[var(--btn-primary-bg)] px-3 py-1.5 font-mono text-[11px] font-semibold text-[var(--btn-primary-text)] transition-colors hover:bg-[var(--btn-primary-hover)] disabled:opacity-50"
                  >
                    {isDownloadingBatchZip ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Download className="h-3.5 w-3.5" />
                    )}
                    <span>{isEn ? "Download collection (.zip)" : "Descargar colección (.zip)"}</span>
                  </button>
                )}

              <button
                type="button"
                onClick={() => setActiveBatch(null)}
                className="rounded-md p-1 text-[var(--text-muted)] hover:bg-[var(--bg-subtle)] hover:text-[var(--text-ink)]"
                title={t.close}
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          </div>

          <div className="mt-2 divide-y divide-[var(--border-hairline)]">
            {activeBatch.files.map((item, i) => (
              <div
                key={`${item.filename}-${i}`}
                className="flex flex-wrap items-center justify-between gap-2 py-2.5 text-xs"
              >
                <div className="min-w-0">
                  <span className="font-mono font-medium text-[var(--text-ink)]">
                    {item.filename}
                  </span>
                  {item.error && (
                    <p className="mt-0.5 text-[11px] text-[var(--crimson)]">{item.error}</p>
                  )}
                </div>

                <div className="flex items-center gap-3">
                  <span
                    className={`font-mono text-[11px] font-semibold uppercase ${
                      item.status === "completed"
                        ? "text-[var(--emerald)]"
                        : item.status === "failed"
                          ? "text-[var(--crimson)]"
                          : item.status === "running"
                            ? "text-[var(--cobalt)]"
                            : "text-[var(--text-muted)]"
                    }`}
                  >
                    {item.status === "completed"
                      ? "✓ "
                      : item.status === "failed"
                        ? "✕ "
                        : ""}
                    {item.status}
                  </span>

                  {item.status === "completed" && item.review_id && (
                    <button
                      type="button"
                      onClick={() => onOpenExistingReview(item.review_id as string)}
                      className="inline-flex items-center gap-1 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] px-2 py-0.5 font-mono text-[11px] font-medium text-[var(--text-ink)] hover:border-[var(--cobalt)] hover:text-[var(--cobalt)]"
                    >
                      <span>{t.open}</span>
                      <ArrowRight className="h-3 w-3" />
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </motion.section>
      )}

      <ForensicExampleSection
        onOpenSample={() => void handleQuickDemo("demo-drift-retraction")}
        isLoading={isLoadingDemo}
      />

      {demoReviews.length > 0 && (
        <motion.div variants={itemVariants} className="space-y-3">
          <div className="flex items-center justify-between border-b border-[var(--border-hairline)] pb-2">
            <span className="font-mono text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--text-muted)]">
              {t.preloadedDossiers}
            </span>
            <span className="font-mono text-[11px] text-[var(--text-muted)]">
              {t.readyToExplore}
            </span>
          </div>

          <div className="grid grid-cols-1 divide-y divide-[var(--border-hairline)] overflow-hidden rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)] md:grid-cols-3 md:divide-x md:divide-y-0">
            {demoReviews.map((demo) => (
              <button
                key={demo.review_id}
                type="button"
                onClick={() => handleQuickDemo(demo.review_id)}
                className="group flex flex-col justify-between p-4 text-left transition-colors duration-150 hover:bg-[var(--bg-paper)]"
              >
                <div className="flex items-center justify-between gap-2 font-mono text-[11px]">
                  <span className="text-[var(--text-muted)]">{demo.review_id}</span>
                  {demo.overall_fidelity_score !== null && (
                    <span className="font-semibold tabular-nums text-[var(--text-ink)]">
                      {demo.overall_fidelity_score}/100
                    </span>
                  )}
                </div>

                <p className="mt-2 line-clamp-2 font-display text-[15px] font-semibold leading-snug text-[var(--text-ink)] group-hover:text-[var(--cobalt)]">
                  {demo.title || demo.review_id}
                </p>

                <div className="mt-3 flex items-center justify-between border-t border-[var(--border-hairline)] pt-2.5 text-[11px] text-[var(--text-muted)]">
                  <span className="font-mono">
                    {demo.claims_count} {t.claimsTraced}
                  </span>
                  <span className="inline-flex items-center gap-1 font-medium text-[var(--cobalt)]">
                    {t.open}
                    <ArrowRight className="h-3 w-3 transition-transform duration-150 group-hover:translate-x-0.5" />
                  </span>
                </div>
              </button>
            ))}
          </div>
        </motion.div>
      )}
    </motion.div>
  );
}
