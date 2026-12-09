import { useEffect, useRef, useState } from "react";
import { motion } from "framer-motion";
import {
  GlobalWorkerOptions,
  getDocument,
  type PDFDocumentProxy,
  type RenderTask,
} from "pdfjs-dist";
import {
  ChevronLeft,
  ChevronRight,
  Crosshair,
  FileWarning,
  Loader2,
  Maximize2,
  Minus,
  Plus,
} from "lucide-react";
import { VERDICT_META, type BoundingBox, type Verdict } from "../lib/api";

GlobalWorkerOptions.workerSrc = new URL(
  "pdfjs-dist/build/pdf.worker.min.mjs",
  import.meta.url
).toString();

export interface PdfClaimMarker {
  claimId: string;
  bbox: BoundingBox;
  verdict?: Verdict;
  label?: string;
}

interface PdfHighlightViewerProps {
  pdfUrl: string;
  highlightBbox: BoundingBox | null;
  highlightVerdict?: Verdict;
  claimMarkers?: PdfClaimMarker[];
  selectedClaimId?: string | null;
  onSelectClaim?: (claimId: string) => void;
}

export function PdfHighlightViewer({
  pdfUrl,
  highlightBbox,
  highlightVerdict,
  claimMarkers,
  selectedClaimId,
  onSelectClaim,
}: PdfHighlightViewerProps) {
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const pageWrapperRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const renderTaskRef = useRef<RenderTask | null>(null);

  const [pdfDoc, setPdfDoc] = useState<PDFDocumentProxy | null>(null);
  const [pageNumber, setPageNumber] = useState<number>(1);
  const [numPages, setNumPages] = useState<number>(0);
  const [containerWidth, setContainerWidth] = useState<number>(0);
  const [zoomMultiplier, setZoomMultiplier] = useState<number>(1.0);
  const [effectiveScale, setEffectiveScale] = useState<number>(1.0);
  const [renderedTick, setRenderedTick] = useState<number>(0);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const el = scrollContainerRef.current;
    if (!el) return;

    const updateWidth = () => {
      const w = el.clientWidth;
      if (w > 0) {
        setContainerWidth(w);
      }
    };

    updateWidth();
    const observer = new ResizeObserver(() => {
      updateWidth();
    });
    observer.observe(el);

    return () => {
      observer.disconnect();
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    setIsLoading(true);
    setError(null);
    setPdfDoc(null);

    const loadingTask = getDocument(pdfUrl);
    loadingTask.promise
      .then((doc) => {
        if (cancelled) {
          void doc.destroy();
          return;
        }
        setPdfDoc(doc);
        setNumPages(doc.numPages);
        setPageNumber(1);
        setZoomMultiplier(1.0);
        setIsLoading(false);
      })
      .catch((err) => {
        if (cancelled) return;
        setError(
          err instanceof Error
            ? `Could not load PDF: ${err.message}`
            : "Could not load the PDF file."
        );
        setIsLoading(false);
      });

    return () => {
      cancelled = true;
      void loadingTask.destroy();
    };
  }, [pdfUrl]);

  useEffect(() => {
    if (!highlightBbox || numPages === 0) return;
    const clampedPage = Math.max(1, Math.min(numPages, highlightBbox.page));
    setPageNumber(clampedPage);
  }, [highlightBbox, numPages]);

  useEffect(() => {
    if (!pdfDoc || !canvasRef.current) return;
    let cancelled = false;

    const renderPage = async () => {
      try {
        if (renderTaskRef.current) {
          renderTaskRef.current.cancel();
          renderTaskRef.current = null;
        }

        const page = await pdfDoc.getPage(pageNumber);
        if (cancelled) return;

        const unscaledViewport = page.getViewport({ scale: 1.0 });
        const horizontalPadding = 40;
        const measuredWidth =
          containerWidth > 120
            ? containerWidth - horizontalPadding
            : (scrollContainerRef.current?.clientWidth ?? 640) - horizontalPadding;

        const fitScale = Math.min(
          1.28,
          Math.max(0.45, measuredWidth / Math.max(unscaledViewport.width, 1))
        );
        const computedScale = Number((fitScale * zoomMultiplier).toFixed(3));
        setEffectiveScale(computedScale);

        const viewport = page.getViewport({ scale: computedScale });
        const canvas = canvasRef.current;
        if (!canvas) return;

        const ctx = canvas.getContext("2d");
        if (!ctx) return;

        const dpr = window.devicePixelRatio || 1;
        canvas.width = Math.floor(viewport.width * dpr);
        canvas.height = Math.floor(viewport.height * dpr);
        canvas.style.width = `${Math.floor(viewport.width)}px`;
        canvas.style.height = `${Math.floor(viewport.height)}px`;

        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

        const task = page.render({ canvasContext: ctx, viewport });
        renderTaskRef.current = task;
        await task.promise;
        if (!cancelled) {
          setRenderedTick((t) => t + 1);
        }
      } catch (err) {
        if (cancelled) return;
        if (err instanceof Error && err.name === "RenderingCancelledException") return;
        setError("Failed to render the PDF page.");
      }
    };

    void renderPage();

    return () => {
      cancelled = true;
      if (renderTaskRef.current) {
        renderTaskRef.current.cancel();
        renderTaskRef.current = null;
      }
    };
  }, [pdfDoc, pageNumber, containerWidth, zoomMultiplier]);

  const showOverlay =
    highlightBbox !== null &&
    highlightBbox.page === pageNumber &&
    highlightBbox.page_width > 0 &&
    highlightBbox.page_height > 0;

  useEffect(() => {
    if (!showOverlay || !highlightBbox) return;
    const container = scrollContainerRef.current;
    const wrapper = pageWrapperRef.current;
    if (!container || !wrapper) return;

    const pagePixelHeight = wrapper.clientHeight;
    if (pagePixelHeight <= 0) return;

    const highlightCenterRatio =
      (highlightBbox.y0 + highlightBbox.y1) / 2 / highlightBbox.page_height;
    const targetY =
      wrapper.offsetTop +
      highlightCenterRatio * pagePixelHeight -
      container.clientHeight * 0.42;

    container.scrollTo({
      top: Math.max(0, targetY),
      behavior: "smooth",
    });
  }, [showOverlay, highlightBbox, renderedTick]);

  const accentHex = highlightVerdict
    ? VERDICT_META[highlightVerdict].accentHex
    : "#047857";

  return (
    <div className="flex h-full min-h-0 w-full flex-col bg-[var(--bg-desk)]">
      <div className="flex h-11 shrink-0 items-center justify-between gap-2 border-b border-[var(--border-hairline)] bg-[var(--bg-card)] px-4">
        <div className="flex items-center gap-1">
          <button
            type="button"
            disabled={pageNumber <= 1}
            onClick={() => setPageNumber((p) => Math.max(1, p - 1))}
            className="rounded p-1 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-desk)] hover:text-[var(--text-ink)] disabled:opacity-30"
            title="Previous page"
          >
            <ChevronLeft className="h-3.5 w-3.5" />
          </button>
          <span className="min-w-[58px] text-center font-mono text-[11px] font-medium text-[var(--text-ink)]">
            {numPages > 0
              ? `${String(pageNumber).padStart(2, "0")} / ${String(numPages).padStart(2, "0")}`
              : "—"}
          </span>
          <button
            type="button"
            disabled={pageNumber >= numPages}
            onClick={() => setPageNumber((p) => Math.min(numPages, p + 1))}
            className="rounded p-1 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-desk)] hover:text-[var(--text-ink)] disabled:opacity-30"
            title="Next page"
          >
            <ChevronRight className="h-3.5 w-3.5" />
          </button>
        </div>

        <div className="flex items-center gap-1">
          {highlightBbox && highlightBbox.page !== pageNumber && (
            <motion.button
              type="button"
              whileTap={{ scale: 0.97 }}
              onClick={() => setPageNumber(highlightBbox.page)}
              className="mr-1 inline-flex items-center gap-1 rounded border border-[var(--border-hairline)] bg-[var(--bg-card)] px-2 py-0.5 font-mono text-[10px] font-medium text-[var(--text-ink)] transition-colors hover:border-[var(--text-ink)]"
            >
              <Crosshair className="h-3 w-3" />
              P.{String(highlightBbox.page).padStart(2, "0")}
            </motion.button>
          )}
          <button
            type="button"
            onClick={() =>
              setZoomMultiplier((z) => Math.max(0.65, Number((z - 0.12).toFixed(2))))
            }
            className="rounded p-1 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-desk)] hover:text-[var(--text-ink)]"
            title="Zoom out"
          >
            <Minus className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setZoomMultiplier(1.0)}
            className="min-w-[46px] rounded px-1.5 py-0.5 text-center font-mono text-[11px] text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-desk)] hover:text-[var(--text-ink)]"
            title="Fit to panel width"
          >
            {Math.round(effectiveScale * 100)}%
          </button>
          <button
            type="button"
            onClick={() =>
              setZoomMultiplier((z) => Math.min(1.85, Number((z + 0.12).toFixed(2))))
            }
            className="rounded p-1 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-desk)] hover:text-[var(--text-ink)]"
            title="Zoom in"
          >
            <Plus className="h-3.5 w-3.5" />
          </button>
          {zoomMultiplier !== 1.0 && (
            <button
              type="button"
              onClick={() => setZoomMultiplier(1.0)}
              className="rounded p-1 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-desk)] hover:text-[var(--text-ink)]"
              title="Reset auto-fit"
            >
              <Maximize2 className="h-3 w-3" />
            </button>
          )}
        </div>
      </div>

      <div
        ref={scrollContainerRef}
        className="relative min-h-0 flex-1 overflow-auto bg-[var(--bg-desk)] px-5 py-6"
      >
        {isLoading ? (
          <div className="mx-auto max-w-[540px] space-y-4 rounded-sm border border-[var(--border-hairline)] bg-[var(--bg-card)] p-6 shadow-sm">
            <div className="flex items-center justify-between font-mono text-[10px] text-[var(--text-muted)]">
              <span className="inline-flex items-center gap-2">
                <Loader2 className="h-3 w-3 animate-spin text-[var(--text-muted)]" />
                Loading PDF document...
              </span>
              <span>Visual anchor</span>
            </div>
            <div className="shimmer-skeleton-light h-6 w-4/5 rounded" />
            <div className="shimmer-skeleton-light h-3 w-2/5 rounded" />
            <div className="space-y-2 pt-2">
              <div className="shimmer-skeleton-light h-2.5 w-full rounded" />
              <div className="shimmer-skeleton-light h-2.5 w-11/12 rounded" />
              <div className="shimmer-skeleton-light h-2.5 w-5/6 rounded" />
            </div>
            <div className="grid grid-cols-2 gap-4 pt-3">
              <div className="space-y-2">
                <div className="shimmer-skeleton-light h-2.5 w-full rounded" />
                <div className="shimmer-skeleton-light h-2.5 w-10/12 rounded" />
                <div className="shimmer-skeleton-light h-2.5 w-full rounded" />
                <div className="shimmer-skeleton-light h-2.5 w-3/4 rounded" />
              </div>
              <div className="space-y-2">
                <div className="shimmer-skeleton-light h-2.5 w-full rounded" />
                <div className="shimmer-skeleton-light h-2.5 w-11/12 rounded" />
                <div className="shimmer-skeleton-light h-2.5 w-5/6 rounded" />
                <div className="shimmer-skeleton-light h-2.5 w-full rounded" />
              </div>
            </div>
          </div>
        ) : error ? (
          <div className="flex h-full min-h-[300px] flex-col items-center justify-center gap-2 px-4 text-center text-xs text-[var(--text-muted)]">
            <FileWarning className="h-5 w-5 text-[var(--text-muted)]" />
            <p>{error}</p>
          </div>
        ) : (
          <div className="mx-auto flex w-fit justify-center">
            <div
              ref={pageWrapperRef}
              className="relative inline-block overflow-hidden rounded-[2px] border border-[var(--border-strong)] shadow-[0_2px_12px_rgba(11,18,32,0.10)]"
            >
              <canvas ref={canvasRef} className="mx-auto block bg-white" />

              {claimMarkers && claimMarkers.length > 0
                ? claimMarkers
                    .filter(
                      (m) =>
                        m.bbox.page === pageNumber &&
                        m.bbox.page_width > 0 &&
                        m.bbox.page_height > 0
                    )
                    .map((marker) => {
                      const isSelected = marker.claimId === selectedClaimId;
                      const colorHex = marker.verdict
                        ? VERDICT_META[marker.verdict].accentHex
                        : "#10b981";
                      return (
                        <motion.button
                          key={`${marker.claimId}-${marker.bbox.page}-${marker.bbox.y0}`}
                          type="button"
                          onClick={() => onSelectClaim?.(marker.claimId)}
                          title={marker.label ?? marker.claimId}
                          initial={{ opacity: 0 }}
                          animate={{ opacity: 1 }}
                          transition={{ duration: 0.2 }}
                          className="absolute cursor-pointer rounded-sm text-left transition-all duration-200 hover:brightness-125 focus:outline-none"
                          style={{
                            left: `${(marker.bbox.x0 / marker.bbox.page_width) * 100}%`,
                            top: `${(marker.bbox.y0 / marker.bbox.page_height) * 100}%`,
                            width: `${((marker.bbox.x1 - marker.bbox.x0) / marker.bbox.page_width) * 100}%`,
                            height: `${((marker.bbox.y1 - marker.bbox.y0) / marker.bbox.page_height) * 100}%`,
                            backgroundColor: isSelected ? `${colorHex}26` : `${colorHex}12`,
                            border: isSelected
                              ? `1.5px solid ${colorHex}dd`
                              : `1px dashed ${colorHex}66`,
                            zIndex: isSelected ? 10 : 5,
                          }}
                        >
                          {isSelected && (
                            <>
                              <motion.span
                                initial={{ opacity: 0, x: -3, y: -3 }}
                                animate={{ opacity: 1, x: 0, y: 0 }}
                                transition={{ duration: 0.22 }}
                                className="pointer-events-none absolute -left-[3px] -top-[3px] h-2 w-2 border-l-2 border-t-2"
                                style={{ borderColor: colorHex }}
                              />
                              <motion.span
                                initial={{ opacity: 0, x: 3, y: -3 }}
                                animate={{ opacity: 1, x: 0, y: 0 }}
                                transition={{ duration: 0.22 }}
                                className="pointer-events-none absolute -right-[3px] -top-[3px] h-2 w-2 border-r-2 border-t-2"
                                style={{ borderColor: colorHex }}
                              />
                              <motion.span
                                initial={{ opacity: 0, x: -3, y: 3 }}
                                animate={{ opacity: 1, x: 0, y: 0 }}
                                transition={{ duration: 0.22 }}
                                className="pointer-events-none absolute -bottom-[3px] -left-[3px] h-2 w-2 border-b-2 border-l-2"
                                style={{ borderColor: colorHex }}
                              />
                              <motion.span
                                initial={{ opacity: 0, x: 3, y: 3 }}
                                animate={{ opacity: 1, x: 0, y: 0 }}
                                transition={{ duration: 0.22 }}
                                className="pointer-events-none absolute -bottom-[3px] -right-[3px] h-2 w-2 border-b-2 border-r-2"
                                style={{ borderColor: colorHex }}
                              />
                            </>
                          )}
                        </motion.button>
                      );
                    })
                : showOverlay &&
                  highlightBbox && (
                    <motion.div
                      key={`${highlightBbox.page}-${highlightBbox.x0}-${highlightBbox.y0}`}
                      initial={{ opacity: 0, scale: 0.99 }}
                      animate={{ opacity: 1, scale: 1 }}
                      transition={{ duration: 0.24, ease: [0.22, 1, 0.36, 1] }}
                      className="pointer-events-none absolute rounded-sm transition-all duration-300 ease-out"
                      style={{
                        left: `${(highlightBbox.x0 / highlightBbox.page_width) * 100}%`,
                        top: `${(highlightBbox.y0 / highlightBbox.page_height) * 100}%`,
                        width: `${((highlightBbox.x1 - highlightBbox.x0) / highlightBbox.page_width) * 100}%`,
                        height: `${((highlightBbox.y1 - highlightBbox.y0) / highlightBbox.page_height) * 100}%`,
                        backgroundColor: `${accentHex}24`,
                        border: `1.5px solid ${accentHex}cc`,
                      }}
                    />
                  )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
