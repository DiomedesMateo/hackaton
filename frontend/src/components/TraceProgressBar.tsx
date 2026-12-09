import { useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, animate, motion, useMotionValue, useTransform } from "framer-motion";
import { useLanguage } from "../i18n/LanguageContext";
import type { ReviewStatus, TraceEvent } from "../lib/api";

interface TraceProgressBarProps {
  reviewId?: string | null;
  stage: ReviewStatus;
  progress: number;
  latestEvent: TraceEvent | null;
  events: TraceEvent[];
  isConnected: boolean;
  error: string | null;
  onCancel?: () => void;
}

const STAGE_ORDER: Record<ReviewStatus, number> = {
  PENDING: -1,
  PARSING: 0,
  EXTRACTING: 1,
  TRACING: 2,
  VERIFYING: 3,
  COMPLETED: 4,
  FAILED: -1,
};

export function TraceProgressBar({
  reviewId,
  stage,
  progress,
  latestEvent,
  events,
  isConnected,
  error,
  onCancel,
}: TraceProgressBarProps) {
  const { t } = useLanguage();
  const currentIdx = STAGE_ORDER[stage] ?? -1;
  const isFailed = stage === "FAILED";
  const isDoneAll = stage === "COMPLETED";
  const safeProgress = Number.isFinite(progress) ? Math.max(0, Math.min(100, progress)) : 0;
  const clampedProgress = Math.max(2, safeProgress);

  const startedAtRef = useRef<number>(Date.now());
  const [elapsedSec, setElapsedSec] = useState<number>(0);

  useEffect(() => {
    startedAtRef.current = Date.now();
    setElapsedSec(0);
  }, [reviewId]);

  useEffect(() => {
    if (isDoneAll || isFailed) return;
    const id = window.setInterval(() => {
      setElapsedSec(Math.floor((Date.now() - startedAtRef.current) / 1000));
    }, 1000);
    return () => window.clearInterval(id);
  }, [isDoneAll, isFailed]);

  const count = useMotionValue(safeProgress);
  const displayPct = useTransform(count, (latest) => `${Math.round(latest)}%`);

  useEffect(() => {
    const controls = animate(count, safeProgress, {
      duration: 0.45,
      ease: [0.22, 1, 0.36, 1],
    });
    return () => controls.stop();
  }, [safeProgress, count]);

  const stages = useMemo(
    () => [
      { key: "PARSING" as ReviewStatus, label: t.progressStageParsing, code: "01" },
      { key: "EXTRACTING" as ReviewStatus, label: t.progressStageExtracting, code: "02" },
      { key: "TRACING" as ReviewStatus, label: t.progressStageTracing, code: "03" },
      { key: "VERIFYING" as ReviewStatus, label: t.progressStageVerifying, code: "04" },
      { key: "COMPLETED" as ReviewStatus, label: t.progressStageCompleted, code: "05" },
    ],
    [t]
  );

  const stageHeadline: Record<ReviewStatus, string> = {
    PENDING: t.progressHeadlinePending,
    PARSING: t.progressHeadlineParsing,
    EXTRACTING: t.progressHeadlineExtracting,
    TRACING: t.progressHeadlineTracing,
    VERIFYING: t.progressHeadlineVerifying,
    COMPLETED: t.progressHeadlineCompleted,
    FAILED: t.progressHeadlineFailed,
  };

  const docMeta = useMemo(() => {
    let title: string | null = null;
    let pages: number | null = null;
    let refs: number | null = null;
    for (const ev of events) {
      const p = ev.payload ?? {};
      if (typeof p.title === "string" && p.title.trim()) title = p.title.trim();
      if (typeof p.page_count === "number") pages = p.page_count;
      if (typeof p.references_count === "number") refs = p.references_count;
    }
    return { title, pages, refs };
  }, [events]);

  const etaLabel = useMemo(() => {
    if (isDoneAll || isFailed || safeProgress < 12 || safeProgress >= 99 || elapsedSec < 3) {
      return null;
    }
    const estRemaining = Math.round((elapsedSec * (100 - safeProgress)) / safeProgress);
    const bounded = Math.max(2, Math.min(240, estRemaining));
    return `~${bounded}s ${t.progressRemaining}`;
  }, [elapsedSec, isDoneAll, isFailed, safeProgress, t.progressRemaining]);

  const resolvedReviewId = reviewId || latestEvent?.review_id || null;
  const statusEyebrow = isFailed
    ? t.progressAuditFailed
    : isDoneAll
      ? t.progressAuditCompleted
      : isConnected
        ? t.progressAuditRunning
        : t.progressSyncing;

  const visibleEvents = events.slice(-10);

  return (
    <div className="mx-auto w-full max-w-4xl space-y-5">
      <motion.section
        initial={{ opacity: 0, y: 6 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.24, ease: [0.22, 1, 0.36, 1] }}
        className="overflow-hidden rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)] text-[var(--text-ink)]"
      >
        <div className="p-6 sm:p-7">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="min-w-0 flex-1 space-y-1.5">
              <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] uppercase tracking-[0.12em] text-[var(--text-muted)]">
                {!isDoneAll && !isFailed ? (
                  <span className="relative flex h-2 w-2 shrink-0 items-center justify-center">
                    <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-[var(--cobalt)] opacity-60" />
                    <span className="relative inline-flex h-2 w-2 rounded-full bg-[var(--cobalt)]" />
                  </span>
                ) : (
                  <span
                    className={`font-semibold ${
                      isFailed ? "text-[var(--crimson)]" : "text-[var(--emerald)]"
                    }`}
                  >
                    {isFailed ? "✕" : "✓"}
                  </span>
                )}
                <span>{statusEyebrow}</span>
                {resolvedReviewId && (
                  <>
                    <span className="opacity-45">·</span>
                    <span className="lowercase text-[var(--cobalt)]">{resolvedReviewId}</span>
                  </>
                )}
              </div>

              <div className="min-h-[34px]">
                <AnimatePresence mode="wait">
                  <motion.h2
                    key={stage}
                    initial={{ opacity: 0, y: 3 }}
                    animate={{ opacity: 1, y: 0 }}
                    exit={{ opacity: 0, y: -3 }}
                    transition={{ duration: 0.16 }}
                    className="font-display text-2xl font-semibold tracking-tight text-[var(--text-ink)] sm:text-3xl"
                  >
                    {stageHeadline[stage] ?? t.progressHeadlineParsing}
                  </motion.h2>
                </AnimatePresence>
              </div>

              <p className="text-sm text-[var(--text-muted)]">
                {docMeta.title ? (
                  <>
                    <span className="font-medium text-[var(--text-ink)]">{docMeta.title}</span>
                    {(docMeta.pages !== null || docMeta.refs !== null) && (
                      <span className="ml-2 font-mono text-xs text-[var(--text-muted)]">
                        ·{" "}
                        {[
                          docMeta.pages !== null ? `${docMeta.pages} ${t.progressPagesUnit}` : null,
                          docMeta.refs !== null ? `${docMeta.refs} ${t.progressRefsUnit}` : null,
                        ]
                          .filter(Boolean)
                          .join(" · ")}
                      </span>
                    )}
                  </>
                ) : (
                  latestEvent?.message ?? t.progressWaitingStream
                )}
              </p>
            </div>

            <div className="shrink-0 text-right">
              <motion.div className="font-mono text-3xl font-semibold leading-none tabular-nums text-[var(--text-ink)] sm:text-4xl">
                {displayPct}
              </motion.div>
              {etaLabel && (
                <div className="mt-1.5 font-mono text-[11px] text-[var(--text-muted)]">{etaLabel}</div>
              )}
            </div>
          </div>

          <div className="mt-6 h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-subtle)]">
            <motion.div
              initial={{ width: 0 }}
              animate={{ width: `${clampedProgress}%` }}
              transition={{ type: "spring", stiffness: 110, damping: 24 }}
              className={`h-full rounded-full ${
                isFailed
                  ? "bg-[var(--crimson)]"
                  : isDoneAll
                    ? "bg-[var(--emerald)]"
                    : "bg-[var(--cobalt)]"
              }`}
            />
          </div>

          <div className="mt-6 grid grid-cols-2 divide-y divide-[var(--border-hairline)] overflow-hidden rounded-md border border-[var(--border-hairline)] sm:grid-cols-5 sm:divide-x sm:divide-y-0">
            {stages.map((step, idx) => {
              const isStepDone = !isFailed && (currentIdx > idx || isDoneAll);
              const isStepActive = !isFailed && currentIdx === idx && !isDoneAll;
              const isStepFailed = isFailed && currentIdx === idx;

              const cellBg = isStepDone
                ? "bg-[var(--emerald-soft)]/50"
                : isStepActive
                  ? "bg-[var(--cobalt-soft)]"
                  : isStepFailed
                    ? "bg-[var(--crimson-soft)]"
                    : "bg-[var(--bg-paper)]";

              const glyphColor = isStepDone
                ? "text-[var(--emerald)]"
                : isStepActive
                  ? "text-[var(--cobalt)]"
                  : isStepFailed
                    ? "text-[var(--crimson)]"
                    : "text-[var(--text-faint)]";

              const glyph = isStepDone ? "✓" : isStepActive ? "›" : isStepFailed ? "✕" : "·";

              const statusText = isStepDone
                ? t.progressStatusDone
                : isStepActive
                  ? t.progressStatusActive
                  : isStepFailed
                    ? t.progressStatusFailed
                    : t.progressStatusQueued;

              return (
                <div key={step.key} className={`flex flex-col justify-between p-3 ${cellBg}`}>
                  <div className="flex items-center justify-between font-mono text-[11px]">
                    <span className={`font-semibold ${glyphColor}`}>{step.code}</span>
                    <span className={`font-semibold ${glyphColor}`}>{glyph}</span>
                  </div>

                  <div className="mt-2">
                    <div className="text-xs font-semibold leading-snug text-[var(--text-ink)]">
                      {step.label}
                    </div>
                    <div className={`mt-0.5 font-mono text-[10px] ${glyphColor}`}>{statusText}</div>
                  </div>
                </div>
              );
            })}
          </div>

          {error && (
            <div className="mt-5 flex flex-wrap items-center justify-between gap-3 rounded-md border border-[var(--crimson-border)] bg-[var(--crimson-soft)] px-4 py-3 text-xs text-[var(--crimson)]">
              <span>✕ {error}</span>
              {onCancel && (
                <button
                  type="button"
                  onClick={onCancel}
                  className="shrink-0 rounded-md border border-[var(--crimson-border)] bg-[var(--bg-card)] px-3 py-1 font-medium text-[var(--text-ink)] transition-colors hover:bg-[var(--bg-subtle)]"
                >
                  {t.backToHome}
                </button>
              )}
            </div>
          )}
        </div>

        <div className="border-t border-[var(--border-hairline)] bg-[var(--bg-paper)]">
          <div className="flex items-center justify-between border-b border-[var(--border-hairline)] px-6 py-2.5 font-mono text-[11px] sm:px-7">
            <span className="font-semibold uppercase tracking-[0.12em] text-[var(--text-muted)]">
              {t.progressLiveLogTitle}
            </span>
            <span className="text-[var(--text-muted)]">
              {events.length} {t.progressEventsWord}
            </span>
          </div>

          <div className="max-h-48 divide-y divide-[var(--border-hairline)]/60 overflow-y-auto px-6 py-1 font-mono text-xs sm:px-7">
            {visibleEvents.length === 0 ? (
              <div className="py-3 text-[var(--text-muted)]">{t.progressWaitingStream}</div>
            ) : (
              visibleEvents.map((ev, i) => {
                const isLatest = i === visibleEvents.length - 1;
                const detMatch = /^(FORENSE|STATS|TABLE-TEXT|EFFECT-SIZE|DATA|GROUNDING|RETRACT):/.exec(
                  ev.message
                );
                const stageCode = detMatch ? detMatch[1] : ev.stage;
                return (
                  <motion.div
                    key={`${ev.timestamp}-${i}`}
                    initial={{ opacity: 0, x: -4 }}
                    animate={{ opacity: 1, x: 0 }}
                    transition={{ duration: 0.14, ease: "easeOut" }}
                    className="flex items-baseline gap-3 py-1.5"
                  >
                    <span
                      className={`w-24 shrink-0 text-[10px] font-semibold uppercase tracking-wider ${
                        detMatch || isLatest ? "text-[var(--cobalt)]" : "text-[var(--text-faint)]"
                      }`}
                    >
                      {stageCode}
                    </span>
                    <span
                      className={`truncate text-xs ${
                        isLatest ? "font-medium text-[var(--text-ink)]" : "text-[var(--text-muted)]"
                      }`}
                    >
                      {ev.message}
                    </span>
                  </motion.div>
                );
              })
            )}
          </div>
        </div>
      </motion.section>

      {!isFailed && !isDoneAll && (
        <div
          aria-hidden="true"
          className="grid grid-cols-1 divide-y divide-[var(--border-hairline)] overflow-hidden rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)] opacity-75 md:grid-cols-12 md:divide-x md:divide-y-0"
        >
          <div className="space-y-3 p-4 md:col-span-3">
            <div className="shimmer-skeleton h-3 w-2/3 rounded" />
            <div className="shimmer-skeleton h-12 w-full rounded" />
            <div className="shimmer-skeleton h-12 w-full rounded" />
            <div className="shimmer-skeleton h-12 w-full rounded" />
          </div>

          <div className="space-y-3 bg-[var(--bg-desk)]/60 p-4 md:col-span-5">
            <div className="flex items-center justify-between">
              <div className="shimmer-skeleton h-3 w-1/3 rounded" />
              <div className="shimmer-skeleton h-3 w-1/4 rounded" />
            </div>
            <div className="shimmer-skeleton h-[170px] w-full rounded" />
          </div>

          <div className="space-y-3 p-4 md:col-span-4">
            <div className="shimmer-skeleton h-3 w-1/2 rounded" />
            <div className="shimmer-skeleton h-10 w-full rounded" />
            <div className="shimmer-skeleton h-[112px] w-full rounded" />
          </div>
        </div>
      )}
    </div>
  );
}
