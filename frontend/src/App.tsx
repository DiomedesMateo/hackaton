import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent } from "react";
import { AnimatePresence, animate, motion, useMotionValue, useTransform } from "framer-motion";
import { ArrowUpRight, ChevronDown, Download, Keyboard, Layers, Loader2, Plus, Search, Trash2, X } from "lucide-react";
import { ClaimsSidebar } from "./components/ClaimsSidebar";
import { CollectionSummaryModal } from "./components/CollectionSummaryModal";
import { DossierView } from "./components/DossierView";
import { DriftTimeline } from "./components/DriftTimeline";
import { EvidenceDiffView } from "./components/EvidenceDiffView";
import { PaperUploader } from "./components/PaperUploader";
import { PdfHighlightViewer, type PdfClaimMarker } from "./components/PdfHighlightViewer";
import { ProvenanceGraph } from "./components/ProvenanceGraph";
import { ThemeToggle } from "./components/ThemeToggle";
import { TraceProgressBar } from "./components/TraceProgressBar";
import { useLanguage } from "./i18n/LanguageContext";
import {
  deleteReview,
  downloadCollectionZip,
  fetchCollectionSummary,
  getExportUrl,
  getPdfUrl,
  getReview,
  listReviews,
  unlockClaimWithPdf,
  useTraceStream,
  type CollectionSummary,
  type ReviewResult,
  type ReviewSummary,
  type TraceEvent,
} from "./lib/api";

type DesktopRightTab = "graph" | "evidence" | "dossier";
type CompactTab = "pdf" | "graph" | "evidence" | "dossier";

function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState<boolean>(() =>
    typeof window !== "undefined" ? window.matchMedia(query).matches : true
  );

  useEffect(() => {
    const mql = window.matchMedia(query);
    const handler = (evt: MediaQueryListEvent) => setMatches(evt.matches);
    setMatches(mql.matches);
    mql.addEventListener("change", handler);
    return () => mql.removeEventListener("change", handler);
  }, [query]);

  return matches;
}

function fidelityGlyphAndClass(score: number | null): { glyph: string; textClass: string } {
  if (score === null) {
    return { glyph: "—", textClass: "text-[var(--text-muted)]" };
  }
  if (score >= 80) {
    return { glyph: "✓", textClass: "text-[var(--emerald)]" };
  }
  if (score >= 55) {
    return { glyph: "▲", textClass: "text-[var(--amber)]" };
  }
  return { glyph: "✕", textClass: "text-[var(--crimson)]" };
}

function formatArchiveDisplayTitle(rawTitle: string): string {
  const trimmed = rawTitle.trim();
  if (!trimmed) return trimmed;
  const letters = trimmed.replace(/[^A-Za-zÁÉÍÓÚÑÜáéíóúñü]/g, "");
  if (letters.length < 6) return trimmed;
  const upperCount = (letters.match(/[A-ZÁÉÍÓÚÑÜ]/g) ?? []).length;
  if (upperCount / letters.length < 0.85) return trimmed;
  const lowered = trimmed.toLocaleLowerCase();
  return lowered.charAt(0).toLocaleUpperCase() + lowered.slice(1);
}

function AnimatedBrandLogo() {
  const [hoverTick, setHoverTick] = useState(0);
  return (
    <span
      onMouseEnter={() => setHoverTick((t) => t + 1)}
      className="flex h-8 w-8 items-center justify-center rounded-lg bg-[var(--text-ink)] text-[var(--bg-card)]"
    >
      <svg
        key={hoverTick}
        viewBox="0 0 20 20"
        className="h-4 w-4"
        fill="none"
        aria-hidden="true"
      >
        <motion.path
          d="M4.5 14.5 C 8 14.5, 8 5.5, 11.5 5.5 L 15.5 5.5"
          stroke="currentColor"
          strokeWidth="1.75"
          strokeLinecap="round"
          initial={{ pathLength: 0 }}
          animate={{ pathLength: 1 }}
          transition={{ duration: 0.45, ease: [0.22, 1, 0.36, 1] }}
        />
        <motion.circle
          cx="4.5"
          cy="14.5"
          r="2"
          fill="currentColor"
          initial={{ scale: 0 }}
          animate={{ scale: 1 }}
          transition={{ duration: 0.2 }}
        />
        <motion.circle
          cx="15.5"
          cy="5.5"
          r="2.1"
          fill="#3B82F6"
          initial={{ scale: 0 }}
          animate={{ scale: 1 }}
          transition={{ delay: 0.25, type: "spring", stiffness: 450, damping: 22 }}
        />
      </svg>
    </span>
  );
}

function AnimatedFidelityTelemetry({
  score,
  label,
}: {
  score: number | null;
  label: string;
}) {
  const motionVal = useMotionValue(0);
  const rounded = useTransform(motionVal, (latest) => latest.toFixed(1));

  useEffect(() => {
    if (score === null) return;
    const controls = animate(motionVal, score, {
      duration: 0.7,
      ease: [0.22, 1, 0.36, 1],
    });
    return () => controls.stop();
  }, [score, motionVal]);

  const { glyph, textClass } = fidelityGlyphAndClass(score);

  return (
    <div className="inline-flex items-center gap-1.5 px-1 font-mono text-[11px] tabular-nums">
      <span className={`text-xs font-semibold ${textClass}`} aria-hidden="true">
        {glyph}
      </span>
      <span className="hidden uppercase tracking-wider text-[var(--text-muted)] sm:inline">
        {label}
      </span>
      <span className={`font-semibold ${textClass}`}>
        {score !== null ? (
          <>
            <motion.span>{rounded}</motion.span>/100
          </>
        ) : (
          "N/A"
        )}
      </span>
    </div>
  );
}

export default function App() {
  const { language, setLanguage, t } = useLanguage();
  const isWideViewport = useMediaQuery("(min-width: 1280px)");

  const [recentReviews, setRecentReviews] = useState<ReviewSummary[]>([]);
  const [activeReviewId, setActiveReviewId] = useState<string | null>(null);
  const [streamingReviewId, setStreamingReviewId] = useState<string | null>(null);
  const [review, setReview] = useState<ReviewResult | null>(null);
  const [selectedClaimId, setSelectedClaimId] = useState<string | null>(null);
  const [desktopRightTab, setDesktopRightTab] = useState<DesktopRightTab>("evidence");
  const [compactTab, setCompactTab] = useState<CompactTab>("pdf");
  const [showAllReviews, setShowAllReviews] = useState<boolean>(false);
  const [archiveQuery, setArchiveQuery] = useState<string>("");
  const [deletingReviewId, setDeletingReviewId] = useState<string | null>(null);
  const [rightPanelWidth, setRightPanelWidth] = useState<number>(480);
  const [isResizingRight, setIsResizingRight] = useState<boolean>(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [collectionOpen, setCollectionOpen] = useState<boolean>(false);
  const [collectionLoading, setCollectionLoading] = useState<boolean>(false);
  const [collectionError, setCollectionError] = useState<string | null>(null);
  const [collectionSummary, setCollectionSummary] = useState<CollectionSummary | null>(null);
  const [exportingZip, setExportingZip] = useState<boolean>(false);
  const initialClaimFromUrlRef = useRef<string | null>(null);

  const handleExportCollectionZip = useCallback(async () => {
    setExportingZip(true);
    setLoadError(null);
    try {
      await downloadCollectionZip({ language });
    } catch (err) {
      setLoadError(
        err instanceof Error ? err.message : "Could not export the collection .zip bundle."
      );
    } finally {
      setExportingZip(false);
    }
  }, [language]);

  const handleOpenCollectionSummary = useCallback(async () => {
    setCollectionOpen(true);
    setCollectionLoading(true);
    setCollectionError(null);
    try {
      const data = await fetchCollectionSummary({ language });
      setCollectionSummary(data);
    } catch (err) {
      setCollectionError(
        err instanceof Error ? err.message : "Could not generate the collection summary."
      );
    } finally {
      setCollectionLoading(false);
    }
  }, [language]);

  const refreshHistory = useCallback(async () => {
    try {
      const items = await listReviews();
      setRecentReviews(items);
    } catch {
      // Backend may still be booting during dev startup
    }
  }, []);

  const loadCompletedReview = useCallback(async (reviewId: string, preferredClaimId?: string | null) => {
    setLoadError(null);
    try {
      const fetched = await getReview(reviewId);
      setReview(fetched);
      const targetClaim = preferredClaimId ?? initialClaimFromUrlRef.current;
      initialClaimFromUrlRef.current = null;

      if (targetClaim && fetched.claims.some((c) => c.claim_id === targetClaim)) {
        setSelectedClaimId(targetClaim);
      } else if (fetched.claims.length > 0) {
        setSelectedClaimId(fetched.claims[0].claim_id);
      } else {
        setSelectedClaimId(null);
      }
      if (fetched.status !== "COMPLETED" && fetched.status !== "FAILED") {
        setStreamingReviewId(reviewId);
      } else {
        setStreamingReviewId(null);
      }
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "Could not load the audit.");
    }
  }, []);

  useEffect(() => {
    void refreshHistory();
    const params = new URLSearchParams(window.location.search);
    const urlReview = params.get("review");
    const urlClaim = params.get("claim");
    if (urlReview) {
      initialClaimFromUrlRef.current = urlClaim;
      setActiveReviewId(urlReview);
      void loadCompletedReview(urlReview, urlClaim);
    }
  }, [refreshHistory, loadCompletedReview]);

  useEffect(() => {
    const url = new URL(window.location.href);
    if (activeReviewId) {
      url.searchParams.set("review", activeReviewId);
      if (selectedClaimId) {
        url.searchParams.set("claim", selectedClaimId);
      } else {
        url.searchParams.delete("claim");
      }
    } else {
      url.searchParams.delete("review");
      url.searchParams.delete("claim");
    }
    window.history.replaceState({}, "", url.toString());
  }, [activeReviewId, selectedClaimId]);

  const handleDeleteReview = useCallback(
    async (reviewId: string, e: ReactMouseEvent) => {
      e.stopPropagation();
      setDeletingReviewId(reviewId);
      try {
        await deleteReview(reviewId);
        setRecentReviews((prev) => prev.filter((r) => r.review_id !== reviewId));
        if (activeReviewId === reviewId) {
          setActiveReviewId(null);
          setReview(null);
          setSelectedClaimId(null);
        }
      } catch (err) {
        setLoadError(err instanceof Error ? err.message : "Could not delete the audit.");
      } finally {
        setDeletingReviewId(null);
      }
    },
    [activeReviewId]
  );

  const handleStartResizeRight = useCallback(
    (e: ReactMouseEvent) => {
      e.preventDefault();
      const startX = e.clientX;
      const startWidth = rightPanelWidth;
      setIsResizingRight(true);
      document.body.style.userSelect = "none";
      document.body.style.cursor = "col-resize";

      const handleMove = (moveEvt: MouseEvent) => {
        const delta = startX - moveEvt.clientX;
        const maxAllowed = Math.min(780, Math.floor(window.innerWidth * 0.52));
        const next = Math.max(340, Math.min(maxAllowed, startWidth + delta));
        setRightPanelWidth(next);
      };

      const handleUp = () => {
        setIsResizingRight(false);
        document.body.style.userSelect = "";
        document.body.style.cursor = "";
        window.removeEventListener("mousemove", handleMove);
        window.removeEventListener("mouseup", handleUp);
      };

      window.addEventListener("mousemove", handleMove);
      window.addEventListener("mouseup", handleUp);
    },
    [rightPanelWidth]
  );

  const handleUnlockPdf = useCallback(
    async (claimId: string, file: File, paperId?: string | null) => {
      if (!activeReviewId) return;
      const updated = await unlockClaimWithPdf(activeReviewId, claimId, file, paperId);
      setReview(updated);
      setSelectedClaimId(claimId);
      void refreshHistory();
    },
    [activeReviewId, refreshHistory]
  );

  const handleStreamComplete = useCallback(
    async (terminal: TraceEvent) => {
      await loadCompletedReview(terminal.review_id);
      setStreamingReviewId(null);
      void refreshHistory();
    },
    [loadCompletedReview, refreshHistory]
  );

  const streamState = useTraceStream(streamingReviewId, handleStreamComplete);

  const handleReviewStarted = (reviewId: string) => {
    setActiveReviewId(reviewId);
    setReview(null);
    setSelectedClaimId(null);
    setDesktopRightTab("evidence");
    setCompactTab("pdf");
    setLoadError(null);
    setStreamingReviewId(reviewId);
  };

  const handleOpenExisting = (reviewId: string) => {
    setActiveReviewId(reviewId);
    setDesktopRightTab("evidence");
    setCompactTab("pdf");
    void loadCompletedReview(reviewId);
  };

  const handleResetToHome = () => {
    setActiveReviewId(null);
    setStreamingReviewId(null);
    setReview(null);
    setSelectedClaimId(null);
    setLoadError(null);
    void refreshHistory();
  };

  const selectedClaim = useMemo(
    () => review?.claims.find((c) => c.claim_id === selectedClaimId) ?? null,
    [review, selectedClaimId]
  );

  const selectedVerdict = useMemo(
    () => review?.verdicts.find((v) => v.claim_id === selectedClaimId) ?? null,
    [review, selectedClaimId]
  );

  const pdfClaimMarkers = useMemo<PdfClaimMarker[]>(() => {
    if (!review) return [];
    const verdictByClaim = new Map(review.verdicts.map((v) => [v.claim_id, v.verdict]));
    return review.claims
      .filter((c) => c.source_span.bbox !== null)
      .map((c) => ({
        claimId: c.claim_id,
        bbox: c.source_span.bbox!,
        verdict: verdictByClaim.get(c.claim_id),
        label: `${c.claim_id}: ${c.text.slice(0, 90)}`,
      }));
  }, [review]);

  useEffect(() => {
    if (!review || review.status !== "COMPLETED") return;

    const handleKeyDown = (evt: KeyboardEvent) => {
      const target = evt.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      if (evt.metaKey || evt.ctrlKey || evt.altKey) return;

      const key = evt.key.toLowerCase();
      if (key === "j" || evt.key === "ArrowDown") {
        if (review.claims.length === 0) return;
        evt.preventDefault();
        const curIdx = review.claims.findIndex((c) => c.claim_id === selectedClaimId);
        const nextIdx = curIdx >= 0 ? (curIdx + 1) % review.claims.length : 0;
        setSelectedClaimId(review.claims[nextIdx].claim_id);
      } else if (key === "k" || evt.key === "ArrowUp") {
        if (review.claims.length === 0) return;
        evt.preventDefault();
        const curIdx = review.claims.findIndex((c) => c.claim_id === selectedClaimId);
        const prevIdx =
          curIdx > 0 ? curIdx - 1 : review.claims.length - 1;
        setSelectedClaimId(review.claims[prevIdx].claim_id);
      } else if (key === "g") {
        evt.preventDefault();
        if (isWideViewport) setDesktopRightTab("graph");
        else setCompactTab("graph");
      } else if (key === "e") {
        evt.preventDefault();
        if (isWideViewport) setDesktopRightTab("evidence");
        else setCompactTab("evidence");
      } else if (key === "d") {
        evt.preventDefault();
        if (isWideViewport) setDesktopRightTab("dossier");
        else setCompactTab("dossier");
      } else if (key === "p" && !isWideViewport) {
        evt.preventDefault();
        setCompactTab("pdf");
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [review, selectedClaimId, isWideViewport]);

  const isRunning =
    Boolean(activeReviewId) &&
    !loadError &&
    (Boolean(streamingReviewId) ||
      review === null ||
      (review.status !== "COMPLETED" && review.status !== "FAILED"));

  const isCompleted = review?.status === "COMPLETED";
  const normalizedArchiveQuery = archiveQuery.trim().toLowerCase();
  const filteredReviews = useMemo(() => {
    if (!normalizedArchiveQuery) return recentReviews;
    return recentReviews.filter(
      (item) =>
        (item.title ?? "").toLowerCase().includes(normalizedArchiveQuery) ||
        item.review_id.toLowerCase().includes(normalizedArchiveQuery)
    );
  }, [recentReviews, normalizedArchiveQuery]);
  const visibleReviews =
    showAllReviews || normalizedArchiveQuery ? filteredReviews : filteredReviews.slice(0, 6);
  const viewKey = !activeReviewId
    ? "view-landing"
    : isRunning
      ? `view-running-${activeReviewId}`
      : review?.status === "FAILED"
        ? `view-failed-${activeReviewId}`
        : `view-completed-${activeReviewId}`;

  return (
    <div
      className={`relative flex flex-col bg-[var(--bg-paper)] text-[var(--text-ink)] ${
        isCompleted ? "h-screen overflow-hidden" : "min-h-screen"
      }`}
    >
      <header className="relative z-30 flex h-14 shrink-0 items-center justify-between gap-4 border-b border-[var(--border-hairline)] bg-[var(--bg-card)] px-4 text-[var(--text-ink)] sm:px-6">
        <div className="flex min-w-0 items-center gap-2.5">
          <button
            type="button"
            onClick={handleResetToHome}
            className="flex shrink-0 items-center gap-2 text-left text-[var(--text-ink)] transition-opacity duration-150 hover:opacity-80"
          >
            <AnimatedBrandLogo />
            <span className="font-display text-[17px] font-semibold tracking-tight">SciTrace</span>
          </button>

          {isCompleted && review && (
            <>
              <span className="font-mono text-xs text-[var(--border-strong)]">/</span>
              <h1 className="max-w-[180px] truncate text-xs font-medium text-[var(--text-ink)] sm:max-w-[320px] md:max-w-[420px] xl:max-w-[540px]">
                {review.root_paper?.title ?? review.review_id}
              </h1>
              {review.root_paper?.year && (
                <span className="hidden shrink-0 font-mono text-[11px] text-[var(--text-muted)] lg:inline">
                  · {review.root_paper.year}
                </span>
              )}
            </>
          )}
        </div>

        {!activeReviewId && (
          <nav className="hidden items-center gap-6 text-xs font-medium text-[var(--text-muted)] md:flex">
            <button
              type="button"
              onClick={() =>
                document.getElementById("audit-section")?.scrollIntoView({ behavior: "smooth" })
              }
              className="text-[var(--text-ink)] transition-colors hover:text-[var(--cobalt)]"
            >
              {language === "en" ? "Audit" : "Auditoría"}
            </button>
            <button
              type="button"
              onClick={() =>
                document.getElementById("archive-section")?.scrollIntoView({ behavior: "smooth" })
              }
              className="transition-colors hover:text-[var(--text-ink)]"
            >
              {language === "en" ? "Archive" : "Archivo"}{" "}
              <span className="font-mono text-[11px] text-[var(--text-faint)]">
                · {recentReviews.length}
              </span>
            </button>
            <button
              type="button"
              onClick={() =>
                document
                  .getElementById("methodology-section")
                  ?.scrollIntoView({ behavior: "smooth" })
              }
              className="transition-colors hover:text-[var(--text-ink)]"
            >
              {language === "en" ? "Methodology" : "Metodología"}
            </button>
          </nav>
        )}

        <div className="flex shrink-0 items-center gap-2">
          {isCompleted && review && (
            <>
              <AnimatedFidelityTelemetry
                score={review.overall_fidelity_score}
                label={language === "en" ? "FIDELITY" : "FIDELIDAD"}
              />

              <span className="hidden h-4 w-px bg-[var(--border-hairline)] sm:inline-block" />

              <a
                href={getExportUrl(review.review_id, "md")}
                download
                className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] px-2.5 font-mono text-[11px] text-[var(--text-muted)] transition-colors duration-150 hover:border-[var(--border-strong)] hover:text-[var(--text-ink)]"
              >
                <Download className="h-3.5 w-3.5" />
                MD
              </a>

              <a
                href={getExportUrl(review.review_id, "json")}
                download
                className="hidden h-8 items-center gap-1.5 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] px-2.5 font-mono text-[11px] text-[var(--text-muted)] transition-colors duration-150 hover:border-[var(--border-strong)] hover:text-[var(--text-ink)] sm:inline-flex"
              >
                <Download className="h-3.5 w-3.5" />
                JSON
              </a>
            </>
          )}

          {activeReviewId && (
            <button
              type="button"
              onClick={handleResetToHome}
              className="inline-flex h-8 items-center gap-1.5 rounded-md bg-[var(--btn-primary-bg)] px-3 text-xs font-semibold text-[var(--btn-primary-text)] transition-colors duration-150 hover:bg-[var(--btn-primary-hover)]"
            >
              <Plus className="h-3.5 w-3.5" />
              <span className="hidden sm:inline">{t.newAudit}</span>
              <span className="sm:hidden">{t.newShort}</span>
            </button>
          )}

          <div
            role="group"
            aria-label="Language"
            className="inline-flex h-8 items-center rounded-md border border-[var(--border-hairline)] bg-[var(--bg-subtle)] p-0.5 font-mono text-[11px]"
          >
            {(["en", "es"] as const).map((code) => {
              const active = language === code;
              return (
                <button
                  key={code}
                  type="button"
                  onClick={() => setLanguage(code)}
                  className={`rounded px-2 py-0.5 uppercase transition-colors duration-150 ${
                    active
                      ? "bg-[var(--bg-card)] font-semibold text-[var(--text-ink)] ring-1 ring-[var(--border-hairline)]"
                      : "text-[var(--text-muted)] hover:text-[var(--text-ink)]"
                  }`}
                >
                  {code}
                </button>
              );
            })}
          </div>

          <ThemeToggle />
        </div>
      </header>

      {loadError && (
        <div className="shrink-0 border-b border-[#C83E2B]/30 bg-[#C83E2B]/10 px-5 py-2.5 text-xs text-[var(--accent-red-text)]">
          {loadError}
        </div>
      )}

      <AnimatePresence mode="wait" initial={false}>
        {!activeReviewId && (
          <motion.main
            key={viewKey}
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2 }}
            className="relative flex-1 overflow-x-clip bg-[var(--bg-paper)]"
          >
            <div className="mx-auto w-full max-w-7xl px-6 py-10 md:px-10 md:py-14">
              <PaperUploader
                recentReviews={recentReviews}
                onReviewStarted={handleReviewStarted}
                onOpenExistingReview={handleOpenExisting}
                onRefreshReviews={setRecentReviews}
              />

              {recentReviews.length > 0 && (
                <section
                  id="archive-section"
                  className="mx-auto mt-16 w-full max-w-6xl scroll-mt-20 space-y-4"
                >
                  <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                    <div className="flex flex-wrap items-center gap-3">
                      <div className="flex items-baseline gap-2">
                        <h2 className="font-mono text-xs font-semibold uppercase tracking-widest text-[var(--text-ink)]">
                          {t.localArchive}
                        </h2>
                        <span className="font-mono text-xs tabular-nums text-[var(--text-muted)]">
                          · {filteredReviews.length}
                          {normalizedArchiveQuery ? ` / ${recentReviews.length}` : ""} {t.records}
                        </span>
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          onClick={() => void handleOpenCollectionSummary()}
                          className="inline-flex items-center gap-1.5 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-ink)] transition-colors hover:border-[var(--cobalt)] hover:text-[var(--cobalt)]"
                        >
                          <Layers className="h-3.5 w-3.5 text-[var(--cobalt)]" />
                          <span>{t.collectionSummaryBtn}</span>
                        </button>

                        <button
                          type="button"
                          disabled={exportingZip}
                          onClick={() => void handleExportCollectionZip()}
                          className="inline-flex items-center gap-1.5 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-ink)] transition-colors hover:border-[var(--cobalt)] hover:text-[var(--cobalt)] disabled:opacity-50"
                        >
                          {exportingZip ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin text-[var(--cobalt)]" />
                          ) : (
                            <Download className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                          )}
                          <span>{t.exportZipBtn}</span>
                        </button>
                      </div>
                    </div>

                    <div className="relative w-full sm:w-64">
                      <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-muted)]" />
                      <input
                        type="text"
                        value={archiveQuery}
                        onChange={(e) => setArchiveQuery(e.target.value)}
                        placeholder={t.searchPlaceholder}
                        aria-label={t.searchPlaceholder}
                        className="w-full rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] py-1.5 pl-8.5 pr-7 text-xs text-[var(--text-ink)] placeholder:text-[var(--text-faint)] transition-colors focus:border-[var(--cobalt)] focus:outline-none"
                      />
                      {archiveQuery && (
                        <button
                          type="button"
                          onClick={() => setArchiveQuery("")}
                          aria-label={t.clearSearch}
                          title={t.clearSearch}
                          className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-0.5 text-[var(--text-muted)] hover:text-[var(--text-ink)]"
                        >
                          <X className="h-3 w-3" />
                        </button>
                      )}
                    </div>
                  </div>

                  {visibleReviews.length === 0 ? (
                    <div className="rounded-lg border border-dashed border-[var(--border-hairline)] bg-[var(--bg-card)] py-12 text-center text-xs text-[var(--text-muted)]">
                      {t.noMatchingReviews} &ldquo;{archiveQuery}&rdquo;.
                    </div>
                  ) : (
                    <div className="overflow-hidden rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)]">
                      <div className="overflow-x-auto">
                        <table className="w-full border-collapse text-left">
                          <thead>
                            <tr className="border-b border-[var(--border-hairline)] bg-[var(--bg-subtle)] font-mono text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                              <th scope="col" className="w-[50%] px-5 py-2.5">
                                {t.colTitle}
                              </th>
                              <th scope="col" className="whitespace-nowrap px-4 py-2.5 text-right">
                                {t.colClaims}
                              </th>
                              <th scope="col" className="whitespace-nowrap px-4 py-2.5 text-right">
                                {t.colFidelity}
                              </th>
                              <th scope="col" className="whitespace-nowrap px-4 py-2.5 text-right">
                                {t.colDate}
                              </th>
                              <th scope="col" className="whitespace-nowrap px-5 py-2.5 text-right">
                                {t.colActions}
                              </th>
                            </tr>
                          </thead>

                          <tbody className="divide-y divide-[var(--border-hairline)]">
                            {visibleReviews.map((item) => {
                              const displayTitle = formatArchiveDisplayTitle(
                                item.title || item.review_id
                              );
                              const fid = fidelityGlyphAndClass(item.overall_fidelity_score);
                              return (
                                <tr
                                  key={item.review_id}
                                  onClick={() => handleOpenExisting(item.review_id)}
                                  className="group cursor-pointer transition-colors duration-150 hover:bg-[var(--bg-paper)]"
                                >
                                  <td className="max-w-[320px] px-5 py-3 sm:max-w-[460px]">
                                    <button
                                      type="button"
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        handleOpenExisting(item.review_id);
                                      }}
                                      title={item.title || item.review_id}
                                      className="block w-full truncate text-left text-sm font-medium text-[var(--text-ink)] transition-colors group-hover:text-[var(--cobalt)]"
                                    >
                                      {displayTitle}
                                    </button>
                                    <span className="mt-0.5 block truncate font-mono text-[11px] text-[var(--text-muted)]">
                                      {item.review_id}
                                    </span>
                                  </td>

                                  <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-xs tabular-nums text-[var(--text-muted)]">
                                    {item.claims_count} {t.claimsWord}
                                  </td>

                                  <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-xs tabular-nums">
                                    {item.overall_fidelity_score !== null ? (
                                      <span className={`inline-flex items-center justify-end gap-1 font-semibold ${fid.textClass}`}>
                                        <span aria-hidden="true">{fid.glyph}</span>
                                        <span>{item.overall_fidelity_score}/100</span>
                                      </span>
                                    ) : (
                                      <span className="text-[var(--text-muted)]">—</span>
                                    )}
                                  </td>

                                  <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-xs tabular-nums text-[var(--text-muted)]">
                                    {new Date(item.created_at).toLocaleDateString()}
                                  </td>

                                  <td className="whitespace-nowrap px-5 py-3 text-right">
                                    <div className="inline-flex items-center justify-end gap-1">
                                      <button
                                        type="button"
                                        disabled={deletingReviewId === item.review_id}
                                        onClick={(e) => void handleDeleteReview(item.review_id, e)}
                                        aria-label={`${t.deleteAudit}: ${displayTitle}`}
                                        title={t.deleteAudit}
                                        className="rounded-md p-1.5 text-[var(--text-muted)] transition-colors duration-150 hover:bg-[var(--crimson-soft)] hover:text-[var(--crimson)] disabled:opacity-40"
                                      >
                                        {deletingReviewId === item.review_id ? (
                                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                        ) : (
                                          <Trash2 className="h-3.5 w-3.5" />
                                        )}
                                      </button>

                                      <button
                                        type="button"
                                        onClick={(e) => {
                                          e.stopPropagation();
                                          handleOpenExisting(item.review_id);
                                        }}
                                        aria-label={`${t.openAudit}: ${displayTitle}`}
                                        title={t.openAudit}
                                        className="rounded-md p-1.5 text-[var(--text-muted)] transition-colors duration-150 hover:bg-[var(--cobalt-soft)] hover:text-[var(--cobalt)]"
                                      >
                                        <ArrowUpRight className="h-4 w-4 transition-transform duration-150 group-hover:translate-x-0.5 group-hover:-translate-y-0.5" />
                                      </button>
                                    </div>
                                  </td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  )}

                  {!normalizedArchiveQuery && filteredReviews.length > 6 && (
                    <div className="flex justify-center pt-1">
                      <button
                        type="button"
                        onClick={() => setShowAllReviews((prev) => !prev)}
                        className="inline-flex items-center gap-1.5 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] px-4 py-1.5 font-mono text-xs font-medium tabular-nums text-[var(--text-ink)] transition-colors hover:border-[var(--cobalt)] hover:text-[var(--cobalt)]"
                      >
                        <span>
                          {showAllReviews
                            ? t.showLess
                            : `${t.showAll} (${recentReviews.length})`}
                        </span>
                        <ChevronDown
                          className={`h-3.5 w-3.5 text-[var(--text-muted)] transition-transform ${
                            showAllReviews ? "rotate-180" : ""
                          }`}
                        />
                      </button>
                    </div>
                  )}
                </section>
              )}
            </div>
          </motion.main>
        )}

        {activeReviewId && isRunning && (
          <motion.main
            key={viewKey}
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2 }}
            className="flex w-full flex-1 items-center justify-center bg-[var(--bg-paper)] px-4 py-12"
          >
            <TraceProgressBar
              reviewId={activeReviewId}
              stage={streamState.stage}
              progress={streamState.progress}
              latestEvent={streamState.latestEvent}
              events={streamState.events}
              isConnected={streamState.isConnected}
              error={streamState.error}
              onCancel={handleResetToHome}
            />
          </motion.main>
        )}

        {activeReviewId && !isRunning && (review?.status === "FAILED" || Boolean(loadError)) && (
          <motion.main
            key={viewKey}
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2 }}
            className="flex flex-1 items-center justify-center bg-[var(--bg-paper)] px-4 py-12"
          >
            <div className="w-full max-w-lg rounded-md border border-[#C83E2B]/35 bg-[var(--bg-card)] p-6">
              <span className="font-mono text-[11px] uppercase tracking-wider text-[var(--accent-red-text)]">
                {t.failedBadge}
              </span>
              <h2 className="mt-1 font-display text-lg font-semibold text-[var(--text-ink)]">
                {t.failedTitle}
              </h2>
              <p className="mt-2 text-xs leading-relaxed text-[var(--text-muted)]">
                {review?.error ?? loadError ?? "An unexpected error occurred during processing."}
              </p>
              <div className="mt-5 flex items-center gap-2.5">
                <button
                  type="button"
                  onClick={handleResetToHome}
                  className="rounded bg-[var(--btn-primary-bg)] px-3.5 py-1.5 text-xs font-semibold text-[var(--btn-primary-text)] transition-colors hover:bg-[var(--btn-primary-hover)]"
                >
                  Volver al inicio
                </button>
                {activeReviewId && (
                  <button
                    type="button"
                    onClick={() => void loadCompletedReview(activeReviewId)}
                    className="rounded border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-3.5 py-1.5 text-xs font-medium text-[var(--text-ink)] transition-colors hover:border-[var(--text-ink)]"
                  >
                    Reintentar carga
                  </button>
                )}
              </div>
            </div>
          </motion.main>
        )}

        {isCompleted && review && isWideViewport && (
          <motion.div
            key={`${viewKey}-wide`}
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2 }}
            className="flex min-h-0 flex-1 bg-[var(--bg-desk)]"
          >
          <div className="h-full w-[310px] shrink-0 border-r border-[var(--border-hairline)] bg-[var(--bg-paper)]">
            <ClaimsSidebar
              claims={review.claims}
              verdicts={review.verdicts}
              selectedClaimId={selectedClaimId}
              onSelectClaim={setSelectedClaimId}
            />
          </div>

          <div className="h-full min-w-0 flex-1 bg-[var(--bg-desk)]">
            <PdfHighlightViewer
              pdfUrl={getPdfUrl(review.review_id)}
              highlightBbox={selectedClaim?.source_span.bbox ?? null}
              highlightVerdict={selectedVerdict?.verdict}
              claimMarkers={pdfClaimMarkers}
              selectedClaimId={selectedClaimId}
              onSelectClaim={setSelectedClaimId}
            />
          </div>

          <div
            role="separator"
            aria-orientation="vertical"
            aria-label="Redimensionar panel forense"
            onMouseDown={handleStartResizeRight}
            className={`group relative z-20 flex w-1.5 shrink-0 cursor-col-resize items-center justify-center transition-colors duration-150 ${
              isResizingRight ? "bg-[var(--cobalt)]/25" : "hover:bg-[var(--cobalt)]/15"
            }`}
          >
            <div
              className={`h-10 w-[2px] rounded-full transition-colors duration-150 ${
                isResizingRight
                  ? "bg-[var(--cobalt)]"
                  : "bg-[var(--border-strong)] group-hover:bg-[var(--cobalt)]"
              }`}
            />
          </div>

          <div
            style={{ width: `${rightPanelWidth}px` }}
            className="flex h-full shrink-0 flex-col border-l border-[var(--border-hairline)] bg-[var(--bg-card)]"
          >
            <div className="flex h-11 shrink-0 items-center justify-between border-b border-[var(--border-hairline)] bg-[var(--bg-card)] px-4">
              <div className="flex h-full items-center gap-5">
                {(
                  [
                    {
                      key: "evidence",
                      label: t.tabEvidence,
                      badge: selectedVerdict?.drift_timeline.length || undefined,
                    },
                    {
                      key: "dossier",
                      label: t.tabDossier,
                      badge: 7,
                    },
                    {
                      key: "graph",
                      label: t.tabGraph,
                      badge: review.graph.nodes.length,
                    },
                  ] as const
                ).map((tab) => {
                  const active = desktopRightTab === tab.key;
                  return (
                    <button
                      key={tab.key}
                      type="button"
                      onClick={() => setDesktopRightTab(tab.key)}
                      className={`relative flex h-full items-center gap-1.5 text-xs font-semibold transition-colors duration-150 ${
                        active
                          ? "text-[var(--cobalt)]"
                          : "text-[var(--text-muted)] hover:text-[var(--text-ink)]"
                      }`}
                    >
                      <span>{tab.label}</span>
                      {typeof tab.badge === "number" && tab.badge > 0 && (
                        <span className="font-mono text-[10px] text-[var(--text-faint)]">
                          · {tab.badge}
                        </span>
                      )}
                      {active && (
                        <motion.span
                          layoutId="desktopRightTabUnderline"
                          transition={{ type: "spring", stiffness: 460, damping: 36 }}
                          className="absolute inset-x-0 bottom-0 h-[2px] bg-[var(--cobalt)]"
                        />
                      )}
                    </button>
                  );
                })}
              </div>

              <span
                title={t.shortcutsTooltip}
                className="inline-flex h-7 w-7 cursor-help items-center justify-center rounded-lg text-[var(--text-muted)] transition-colors duration-150 hover:bg-[var(--bg-subtle)] hover:text-[var(--text-ink)]"
              >
                <Keyboard className="h-3.5 w-3.5" />
              </span>
            </div>

            <div className="relative min-h-0 flex-1 overflow-hidden">
              <AnimatePresence mode="wait" initial={false}>
                {desktopRightTab === "graph" ? (
                  <motion.div
                    key="desktop-graph"
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    transition={{ duration: 0.16 }}
                    className="h-full w-full"
                  >
                    <ProvenanceGraph
                      graph={review.graph}
                      selectedClaimId={selectedClaimId}
                      claims={review.claims}
                      onSelectClaim={(claimId) => {
                        setSelectedClaimId(claimId);
                        setDesktopRightTab("evidence");
                      }}
                      onUnlockPdf={handleUnlockPdf}
                    />
                  </motion.div>
                ) : desktopRightTab === "dossier" ? (
                  <motion.div
                    key="desktop-dossier"
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    transition={{ duration: 0.16 }}
                    className="h-full overflow-y-auto bg-[var(--bg-paper)]"
                  >
                    <DossierView
                      review={review}
                      onSelectClaim={(claimId) => {
                        setSelectedClaimId(claimId);
                        setDesktopRightTab("evidence");
                      }}
                    />
                  </motion.div>
                ) : (
                  <motion.div
                    key="desktop-evidence"
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    transition={{ duration: 0.16 }}
                    className="h-full divide-y divide-[var(--border-hairline)] overflow-y-auto bg-[var(--bg-paper)]"
                  >
                    <EvidenceDiffView
                      claim={selectedClaim}
                      verdict={selectedVerdict}
                      graph={review.graph}
                      onUnlockPdf={handleUnlockPdf}
                    />
                    <DriftTimeline
                      driftSeverity={selectedVerdict?.drift_severity ?? "NONE"}
                      timeline={selectedVerdict?.drift_timeline ?? []}
                    />
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
            </div>
          </motion.div>
        )}

        {isCompleted && review && !isWideViewport && (
          <motion.div
            key={`${viewKey}-compact`}
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2 }}
            className="flex min-h-0 flex-1 flex-col md:flex-row"
          >
          <div className="h-[240px] shrink-0 border-b border-[var(--border-hairline)] bg-[var(--bg-paper)] md:h-full md:w-[275px] md:border-b-0 md:border-r">
            <ClaimsSidebar
              claims={review.claims}
              verdicts={review.verdicts}
              selectedClaimId={selectedClaimId}
              onSelectClaim={setSelectedClaimId}
            />
          </div>

          <div className="flex min-h-0 min-w-0 flex-1 flex-col bg-[var(--bg-card)]">
            <div className="flex h-11 shrink-0 items-center gap-5 border-b border-[var(--border-hairline)] bg-[var(--bg-card)] px-4">
              {(
                [
                  { key: "pdf", label: t.tabPdfShort },
                  { key: "graph", label: t.tabGraph, badge: review.graph.nodes.length },
                  {
                    key: "evidence",
                    label: t.tabEvidence,
                    badge: selectedVerdict?.drift_timeline.length || undefined,
                  },
                  { key: "dossier", label: t.tabDossier, badge: 7 },
                ] as const
              ).map((tab) => {
                const active = compactTab === tab.key;
                return (
                  <button
                    key={tab.key}
                    type="button"
                    onClick={() => setCompactTab(tab.key)}
                    className={`relative flex h-full items-center gap-1.5 text-xs font-semibold transition-colors ${
                      active
                        ? "text-[var(--cobalt)]"
                        : "text-[var(--text-muted)] hover:text-[var(--text-ink)]"
                    }`}
                  >
                    <span>{tab.label}</span>
                    {"badge" in tab && typeof tab.badge === "number" && tab.badge > 0 && (
                      <span className="font-mono text-[10px] text-[var(--text-faint)]">
                        · {tab.badge}
                      </span>
                    )}
                    {active && (
                      <motion.span
                        layoutId="compactMainTabUnderline"
                        transition={{ type: "spring", stiffness: 460, damping: 36 }}
                        className="absolute inset-x-0 bottom-0 h-[2px] bg-[var(--cobalt)]"
                      />
                    )}
                  </button>
                );
              })}
            </div>

            <div className="relative min-h-0 flex-1 overflow-hidden bg-[var(--bg-desk)]">
              <AnimatePresence mode="wait" initial={false}>
                {compactTab === "pdf" && (
                  <motion.div
                    key="compact-pdf"
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    transition={{ duration: 0.15 }}
                    className="h-full w-full"
                  >
                    <PdfHighlightViewer
                      pdfUrl={getPdfUrl(review.review_id)}
                      highlightBbox={selectedClaim?.source_span.bbox ?? null}
                      highlightVerdict={selectedVerdict?.verdict}
                      claimMarkers={pdfClaimMarkers}
                      selectedClaimId={selectedClaimId}
                      onSelectClaim={setSelectedClaimId}
                    />
                  </motion.div>
                )}

                {compactTab === "graph" && (
                  <motion.div
                    key="compact-graph"
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    transition={{ duration: 0.15 }}
                    className="h-full w-full"
                  >
                    <ProvenanceGraph
                      graph={review.graph}
                      selectedClaimId={selectedClaimId}
                      claims={review.claims}
                      onSelectClaim={(claimId) => {
                        setSelectedClaimId(claimId);
                        setCompactTab("evidence");
                      }}
                      onUnlockPdf={handleUnlockPdf}
                    />
                  </motion.div>
                )}

                {compactTab === "evidence" && (
                  <motion.div
                    key="compact-evidence"
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    transition={{ duration: 0.15 }}
                    className="h-full divide-y divide-[var(--border-hairline)] overflow-y-auto bg-[var(--bg-paper)]"
                  >
                    <EvidenceDiffView
                      claim={selectedClaim}
                      verdict={selectedVerdict}
                      graph={review.graph}
                      onUnlockPdf={handleUnlockPdf}
                    />
                    <DriftTimeline
                      driftSeverity={selectedVerdict?.drift_severity ?? "NONE"}
                      timeline={selectedVerdict?.drift_timeline ?? []}
                    />
                  </motion.div>
                )}

                {compactTab === "dossier" && (
                  <motion.div
                    key="compact-dossier"
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    transition={{ duration: 0.15 }}
                    className="h-full overflow-y-auto bg-[var(--bg-paper)]"
                  >
                    <DossierView
                      review={review}
                      onSelectClaim={(claimId) => {
                        setSelectedClaimId(claimId);
                        setCompactTab("evidence");
                      }}
                    />
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
          </div>
          </motion.div>
        )}
      </AnimatePresence>

      <CollectionSummaryModal
        isOpen={collectionOpen}
        isLoading={collectionLoading}
        error={collectionError}
        summary={collectionSummary}
        onClose={() => setCollectionOpen(false)}
        onOpenReview={handleOpenExisting}
      />
    </div>
  );
}
