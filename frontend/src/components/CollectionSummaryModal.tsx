import { Download, Loader2, X } from "lucide-react";
import { useLanguage } from "../i18n/LanguageContext";
import type { CollectionSummary } from "../lib/api";

interface CollectionSummaryModalProps {
  isOpen: boolean;
  isLoading: boolean;
  error: string | null;
  summary: CollectionSummary | null;
  onClose: () => void;
  onOpenReview: (reviewId: string) => void;
}

export function CollectionSummaryModal({
  isOpen,
  isLoading,
  error,
  summary,
  onClose,
  onOpenReview,
}: CollectionSummaryModalProps) {
  const { t } = useLanguage();

  if (!isOpen) return null;

  const handleDownloadMarkdown = () => {
    if (!summary?.markdown) return;
    const blob = new Blob([summary.markdown], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "collection_summary.md";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4 backdrop-blur-xs"
      onClick={onClose}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="flex max-h-[86vh] w-full max-w-3xl flex-col overflow-hidden rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)] text-[var(--text-ink)]"
      >
        <div className="flex items-center justify-between border-b border-[var(--border-hairline)] bg-[var(--bg-card)] px-5 py-3.5 text-[var(--text-ink)]">
          <div className="flex items-baseline gap-2.5">
            <h2 className="font-display text-base font-semibold">{t.collectionModalTitle}</h2>
            {summary && (
              <span className="font-mono text-[11px] text-[var(--text-muted)]">
                · {t.collectionPapersAudited}: {summary.total_papers}
              </span>
            )}
          </div>
          <div className="flex items-center gap-2">
            {summary && summary.total_papers > 0 && (
              <button
                type="button"
                onClick={handleDownloadMarkdown}
                className="inline-flex items-center gap-1.5 rounded-md bg-[var(--btn-primary-bg)] px-3 py-1.5 font-mono text-[11px] font-semibold text-[var(--btn-primary-text)] transition-colors duration-150 hover:bg-[var(--btn-primary-hover)]"
              >
                <Download className="h-3.5 w-3.5" />
                {t.collectionDownloadMd}
              </button>
            )}
            <button
              type="button"
              onClick={onClose}
              title={t.close}
              className="rounded-md p-1.5 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-subtle)] hover:text-[var(--text-ink)]"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        <div className="flex-1 divide-y divide-[var(--border-hairline)] overflow-y-auto">
          {isLoading ? (
            <div className="flex flex-col items-center justify-center gap-2.5 py-16 text-xs text-[var(--text-muted)]">
              <Loader2 className="h-5 w-5 animate-spin text-[var(--cobalt)]" />
              <span>{t.collectionLoading}</span>
            </div>
          ) : error ? (
            <div className="p-5">
              <div className="rounded-md border border-[var(--crimson-border)] bg-[var(--crimson-soft)] p-4 text-xs text-[var(--crimson)]">
                ✕ {error}
              </div>
            </div>
          ) : !summary || summary.total_papers === 0 ? (
            <div className="py-14 text-center text-xs text-[var(--text-muted)]">
              {t.collectionEmpty}
            </div>
          ) : (
            <>
              <div className="bg-[var(--bg-paper)] p-5">
                <p className="text-sm leading-relaxed text-[var(--text-ink)]">
                  {summary.executive_summary}
                </p>
              </div>

              <div className="grid grid-cols-1 divide-y divide-[var(--border-hairline)] sm:grid-cols-2 sm:divide-x sm:divide-y-0">
                <div className="space-y-2.5 p-5">
                  <span className="block font-mono text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                    {t.collectionRecDist}
                  </span>
                  <div className="divide-y divide-[var(--border-hairline)]/60">
                    {Object.entries(summary.recommendation_distribution).map(([k, v]) => (
                      <div key={k} className="flex items-center justify-between py-1.5 text-xs">
                        <span className="font-medium text-[var(--text-ink)]">{k}</span>
                        <span className="font-mono text-xs font-semibold tabular-nums text-[var(--text-ink)]">
                          {v}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>

                <div className="space-y-2.5 p-5">
                  <span className="block font-mono text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                    {t.collectionVerdictDist}
                  </span>
                  <div className="divide-y divide-[var(--border-hairline)]/60">
                    {Object.entries(summary.verdict_distribution).map(([k, v]) => (
                      <div key={k} className="flex items-center justify-between py-1.5 text-xs">
                        <span className="font-medium text-[var(--text-ink)]">{k}</span>
                        <span className="font-mono text-xs font-semibold tabular-nums text-[var(--text-ink)]">
                          {v}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>

              <div className="space-y-2 p-5">
                <span className="block font-mono text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                  {t.collectionPatterns}
                </span>
                {summary.recurring_patterns.length > 0 ? (
                  <ul className="list-disc space-y-1 pl-5 text-xs text-[var(--text-ink)]">
                    {summary.recurring_patterns.map((pat, i) => (
                      <li key={i}>{pat}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-xs text-[var(--text-muted)]">{t.noneRecorded}</p>
                )}
              </div>

              <div className="space-y-2 p-5">
                <span className="block font-mono text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                  {t.collectionCritical} · {summary.critical_findings.length}
                </span>
                {summary.critical_findings.length > 0 ? (
                  <div className="divide-y divide-[var(--border-hairline)]">
                    {summary.critical_findings.map((cf, i) => (
                      <div key={`${cf.review_id}-${cf.claim_id}-${i}`} className="py-2.5 text-xs">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <button
                            type="button"
                            onClick={() => {
                              onClose();
                              onOpenReview(cf.review_id);
                            }}
                            className="font-medium text-[var(--text-ink)] underline-offset-2 hover:text-[var(--cobalt)] hover:underline"
                          >
                            {cf.paper_title}
                          </button>
                          <span className="font-mono text-[11px] font-semibold text-[var(--crimson)]">
                            ✕ {cf.verdict}
                          </span>
                        </div>
                        <span className="mt-0.5 block font-mono text-[10px] text-[var(--text-muted)]">
                          {cf.location}
                        </span>
                        <p className="mt-1 text-[var(--text-muted)]">{cf.summary}</p>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="text-xs text-[var(--text-muted)]">{t.noneRecorded}</p>
                )}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
