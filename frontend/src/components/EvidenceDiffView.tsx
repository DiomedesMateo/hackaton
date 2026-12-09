import { Fragment, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { AlertTriangle, Check, Copy, Loader2, Upload } from "lucide-react";
import {
  VERDICT_META,
  type EvidenceVerdict,
  type ExtractedClaim,
  type TraceGraph,
  type Verdict,
} from "../lib/api";

function verdictGlyph(verdict: Verdict): { glyph: string; textClass: string } {
  switch (verdict) {
    case "SUPPORTED":
      return { glyph: "✓", textClass: "text-[var(--emerald)]" };
    case "OVERGENERALIZED":
      return { glyph: "▲", textClass: "text-[var(--amber)]" };
    case "RETRACTED":
    case "CONTRADICTED":
    case "MISATTRIBUTED":
      return { glyph: "✕", textClass: "text-[var(--crimson)]" };
    default:
      return { glyph: "—", textClass: "text-[var(--text-muted)]" };
  }
}

function verdictHeroCardClasses(verdict: Verdict): string {
  switch (verdict) {
    case "SUPPORTED":
      return "border-[var(--emerald-border)] bg-[var(--emerald-soft)]";
    case "OVERGENERALIZED":
      return "border-[var(--amber-border)] bg-[var(--amber-soft)]";
    case "RETRACTED":
    case "MISATTRIBUTED":
    case "CONTRADICTED":
      return "border-[var(--crimson-border)] bg-[var(--crimson-soft)]";
    default:
      return "border-[var(--border-hairline)] bg-[var(--bg-subtle)]";
  }
}

const METRIC_TOKEN_RE =
  /(?:\b[nN]\s*=\s*[\d,]+(?:\.\d+)?|\bp\s*[<>=≤≥]\s*0?\.\d+(?:e-?\d+)?\b|\b(?:95%\s*)?(?:IC|CI)\s*(?:95%\s*)?(?:[:=]\s*)?[\[\(]?[\d.,]+\s*[-–,]\s*[\d.,]+[\]\)]?|\b(?:AUROC|AUC|HR|OR|RR|F1|BLEU|ROUGE)\s*(?:[:=]\s*|\s+de\s+|\s+of\s+)?\d+(?:[.,]\d+)?%?|\b\d+(?:[.,]\d+)?\s*%|\b\d+(?:[.,]\d+)?\s*(?:×|x|-fold|veces)\b)/i;

const SCOPE_TOKEN_RE =
  /\b(?:in\s+vitro|in\s+vivo|ex\s+vivo|ratones|rat[oó]n|murin[oa]s?|mice|mouse|rodents?|roedores?|humanos?|humans?|pacientes?|patients?|precl[ií]nic[oa]s?|preclinical|cl[ií]nic[oa]s?|clinical|preliminar(?:es)?|preliminary|piloto|pilot|retractad[oa]s?|retracted|observacional(?:es)?|observational|correlaci[oó]n|correlation)\b/i;

const COMBINED_HIGHLIGHT_RE = new RegExp(
  `(${METRIC_TOKEN_RE.source}|${SCOPE_TOKEN_RE.source})`,
  "gi"
);

function HighlightedForensicText({ text }: { text: string }) {
  if (!text) return null;
  const parts = text.split(COMBINED_HIGHLIGHT_RE);
  return (
    <>
      {parts.map((part, idx) => {
        if (!part) return null;
        if (idx % 2 === 1) {
          const isScope = SCOPE_TOKEN_RE.test(part) && !METRIC_TOKEN_RE.test(part);
          return (
            <span
              key={idx}
              className={
                isScope
                  ? "mx-0.5 inline rounded bg-[var(--amber-soft)] px-1.5 py-px font-medium text-[var(--amber)]"
                  : "mx-0.5 inline rounded bg-[var(--cobalt-soft)] px-1.5 py-px font-mono text-[12px] font-medium text-[var(--cobalt)]"
              }
            >
              {part}
            </span>
          );
        }
        return <Fragment key={idx}>{part}</Fragment>;
      })}
    </>
  );
}

interface EvidenceDiffViewProps {
  claim: ExtractedClaim | null;
  verdict: EvidenceVerdict | null;
  graph: TraceGraph;
  onUnlockPdf?: (claimId: string, file: File, paperId?: string | null) => Promise<void>;
}

export function EvidenceDiffView({
  claim,
  verdict,
  graph,
  onUnlockPdf,
}: EvidenceDiffViewProps) {
  const unlockInputRef = useRef<HTMLInputElement | null>(null);
  const [isUnlocking, setIsUnlocking] = useState(false);
  const [unlockError, setUnlockError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    setCopied(false);
  }, [claim?.claim_id]);

  if (!claim) {
    return (
      <div className="flex h-64 items-center justify-center bg-[var(--bg-paper)] px-6 text-center text-xs text-[var(--text-muted)]">
        Select a claim in the left column to compare it against its source evidence.
      </div>
    );
  }

  const currentVerdict: Verdict = verdict?.verdict ?? "UNVERIFIABLE";
  const meta = VERDICT_META[currentVerdict] ?? VERDICT_META.UNVERIFIABLE;
  const confidencePct =
    verdict && typeof verdict.confidence === "number" && Number.isFinite(verdict.confidence)
      ? Math.round(verdict.confidence * 100)
      : null;
  const graphNodes = graph?.nodes ?? [];
  const primaryNode = verdict?.primary_paper_id
    ? graphNodes.find((n) => n.id === verdict.primary_paper_id) ?? null
    : null;
  const canUnlockPaywall =
    Boolean(onUnlockPdf) &&
    (currentVerdict === "UNVERIFIABLE" || primaryNode?.data?.status === "PAYWALL_BLOCKED");

  const handleUnlockFile = async (file: File | undefined) => {
    if (!file || !onUnlockPdf) return;
    setUnlockError(null);
    setIsUnlocking(true);
    try {
      await onUnlockPdf(claim.claim_id, file, primaryNode?.id ?? verdict?.primary_paper_id ?? null);
    } catch (err) {
      setUnlockError(err instanceof Error ? err.message : "Could not unlock with this PDF.");
    } finally {
      setIsUnlocking(false);
      if (unlockInputRef.current) unlockInputRef.current.value = "";
    }
  };

  const handleCopyVerdict = async () => {
    const lines = [
      `[${meta.label.toUpperCase()}${confidencePct !== null ? ` · Confidence ${confidencePct}%` : ""}] (${claim.claim_id})`,
      `Claim: ${claim.text}`,
      `Forensic verdict: ${verdict?.summary ?? "Verification in progress."}`,
    ];
    if (primaryNode) {
      const yearPart = primaryNode.data.year ? ` (${primaryNode.data.year})` : "";
      const doiPart = primaryNode.data.doi ? ` — DOI: ${primaryNode.data.doi}` : "";
      lines.push(`Primary source: ${primaryNode.data.title || primaryNode.id}${yearPart}${doiPart}`);
    }
    if (verdict?.source_quote) {
      lines.push(`Verbatim evidence: "${verdict.source_quote}"`);
    }
    try {
      await navigator.clipboard.writeText(lines.join("\n"));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard API unavailable
    }
  };

  const metricEntries = claim.metrics
    ? [
        { label: "N", value: claim.metrics.sample_size },
        { label: "p-value", value: claim.metrics.p_value },
        { label: "Effect", value: claim.metrics.effect_size },
        { label: "CI", value: claim.metrics.confidence_interval },
        { label: "Population / Dataset", value: claim.metrics.population_or_dataset },
      ].filter((m): m is { label: string; value: string } => Boolean(m.value))
    : [];

  const hasDetailsBlock =
    metricEntries.length > 0 ||
    Boolean(verdict?.methodology_strength) ||
    Boolean(verdict && verdict.warnings.length > 0);

  return (
    <AnimatePresence mode="wait">
      <motion.div
        key={claim.claim_id}
        initial={{ opacity: 0, y: 4 }}
        animate={{ opacity: 1, y: 0 }}
        exit={{ opacity: 0, y: -4 }}
        transition={{ duration: 0.16 }}
        className="space-y-4 bg-[var(--bg-paper)] p-4 text-[var(--text-ink)] sm:p-5"
      >
        <section
          className={`rounded-xl border p-4 transition-colors ${verdictHeroCardClasses(currentVerdict)}`}
        >
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0 space-y-1">
              <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                {(() => {
                  const vg = verdictGlyph(currentVerdict);
                  return (
                    <span className={`inline-flex items-center gap-1 font-semibold uppercase ${vg.textClass}`}>
                      <span aria-hidden="true">{vg.glyph}</span>
                      <span>{meta.shortLabel}</span>
                    </span>
                  );
                })()}
                <span className="text-[var(--text-muted)]">· {claim.claim_id}</span>
              </div>

              <h3 className="font-display text-lg font-semibold tracking-[-0.02em] text-[var(--text-ink)]">
                {meta.label}
              </h3>
            </div>

            {confidencePct !== null && (
              <div className="shrink-0 text-right">
                <span className="block font-mono text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
                  Confidence
                </span>
                <span className="font-mono text-lg font-semibold leading-none text-[var(--text-ink)]">
                  {confidencePct}%
                </span>
              </div>
            )}
          </div>

          {confidencePct !== null && (
            <div className="mt-3 h-1 w-full overflow-hidden rounded-full bg-[var(--border-hairline)]">
              <motion.div
                key={`${claim.claim_id}-${currentVerdict}-${confidencePct}`}
                initial={{ width: 0 }}
                animate={{ width: `${confidencePct}%` }}
                transition={{ duration: 0.5, ease: [0.22, 1, 0.36, 1] }}
                className="h-full rounded-full"
                style={{ backgroundColor: meta.accentHex }}
              />
            </div>
          )}

          <div className="mt-3 border-t border-[var(--border-hairline)] pt-3">
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
                Forensic assessment
              </span>
              <button
                type="button"
                onClick={() => void handleCopyVerdict()}
                className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] font-medium transition-colors ${
                  copied
                    ? "border-[var(--emerald-border)] bg-[var(--emerald-soft)] text-[var(--emerald)]"
                    : "border-[var(--border-hairline)] bg-[var(--bg-card)] text-[var(--text-ink)] hover:border-[var(--cobalt)] hover:text-[var(--cobalt)]"
                }`}
              >
                {copied ? (
                  <>
                    <Check className="h-3 w-3" />
                    Copied
                  </>
                ) : (
                  <>
                    <Copy className="h-3 w-3" />
                    Copy verdict
                  </>
                )}
              </button>
            </div>
            <p className="mt-1.5 text-[13px] leading-relaxed text-[var(--text-ink)]">
              {verdict?.summary ?? "Verification in progress."}
            </p>
          </div>
        </section>

        <section className="space-y-3">
          <div className="space-y-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)] p-4">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-semibold text-[var(--text-ink)]">
                Quote in this manuscript
              </span>
              <span className="font-mono text-[11px] text-[var(--text-muted)]">
                {claim.source_span.section ?? "Body"}
                {claim.source_span.bbox
                  ? ` · P.${String(claim.source_span.bbox.page).padStart(2, "0")}`
                  : ""}
              </span>
            </div>

            <p className="text-[13px] font-medium leading-relaxed text-[var(--text-ink)]">
              <HighlightedForensicText text={claim.text} />
            </p>

            <blockquote className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] px-3.5 py-2.5 text-[13px] leading-relaxed text-[var(--text-ink)]">
              &ldquo;
              <HighlightedForensicText text={claim.source_span.quote} />
              &rdquo;
            </blockquote>

            {claim.cited_ref_labels.length > 0 && (
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1 pt-0.5 font-mono text-[11px] text-[var(--text-muted)]">
                <span className="text-[10px] uppercase tracking-wider">References:</span>
                <span className="text-[var(--text-ink)]">
                  {claim.cited_ref_labels.join(" · ")}
                </span>
              </div>
            )}
          </div>

          <div className="space-y-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)] p-4">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-semibold text-[var(--text-ink)]">
                Primary source evidence
              </span>
              {primaryNode?.data.year && (
                <span className="font-mono text-[11px] text-[var(--text-muted)]">
                  {primaryNode.data.year}
                </span>
              )}
            </div>

            {primaryNode && (
              <div className="space-y-0.5">
                <p className="text-[13px] font-medium leading-snug text-[var(--text-ink)]">
                  {primaryNode.data.title || primaryNode.id}
                </p>
                {primaryNode.data.doi && (
                  <p className="font-mono text-[10px] text-[var(--text-muted)]">
                    DOI: {primaryNode.data.doi}
                  </p>
                )}
              </div>
            )}

            {verdict?.source_quote ? (
              <blockquote className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] px-3.5 py-2.5 text-[13px] leading-relaxed text-[var(--text-ink)]">
                &ldquo;
                <HighlightedForensicText text={verdict.source_quote} />
                &rdquo;
              </blockquote>
            ) : (
              <p className="rounded border border-dashed border-[var(--border-strong)] bg-[var(--bg-subtle)] px-3 py-2 text-xs text-[var(--text-muted)]">
                No verbatim passage accessible (paywall or unresolved reference).
              </p>
            )}

            {canUnlockPaywall && (
              <div className="space-y-2 border-t border-[var(--border-hairline)] pt-3">
                <input
                  ref={unlockInputRef}
                  type="file"
                  accept=".pdf,application/pdf"
                  className="hidden"
                  onChange={(e) => void handleUnlockFile(e.target.files?.[0])}
                />
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs text-[var(--text-muted)]">
                    Have institutional access to the cited PDF?
                  </span>
                  <button
                    type="button"
                    disabled={isUnlocking}
                    onClick={() => unlockInputRef.current?.click()}
                    className="inline-flex items-center gap-1.5 rounded bg-[var(--btn-primary-bg)] px-3 py-1.5 text-[11px] font-semibold text-[var(--btn-primary-text)] transition-colors hover:bg-[var(--btn-primary-hover)] disabled:opacity-50"
                  >
                    {isUnlocking ? (
                      <>
                        <Loader2 className="h-3 w-3 animate-spin" />
                        Re-verifying...
                      </>
                    ) : (
                      <>
                        <Upload className="h-3 w-3" />
                        Unlock with PDF
                      </>
                    )}
                  </button>
                </div>
                {unlockError && (
                  <p className="text-xs text-[var(--accent-red-text)]">{unlockError}</p>
                )}
              </div>
            )}
          </div>
        </section>

        {hasDetailsBlock && (
          <section className="space-y-3 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] p-3.5">
            <span className="block font-mono text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
              Metrics &amp; technical details
            </span>

            {(metricEntries.length > 0 || verdict?.methodology_strength) && (
              <div className="flex flex-wrap gap-2">
                {metricEntries.map((m) => (
                  <div
                    key={m.label}
                    className="rounded border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-2.5 py-1.5"
                  >
                    <span className="block font-mono text-[9px] uppercase tracking-wider text-[var(--text-muted)]">
                      {m.label}
                    </span>
                    <span className="mt-0.5 block font-mono text-xs font-medium text-[var(--text-ink)]">
                      {m.value}
                    </span>
                  </div>
                ))}

                {verdict?.methodology_strength && (
                  <div className="rounded border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-2.5 py-1.5">
                    <span className="block font-mono text-[9px] uppercase tracking-wider text-[var(--text-muted)]">
                      Methodology
                    </span>
                    <span className="mt-0.5 block font-mono text-xs font-medium text-[var(--text-ink)]">
                      {verdict.methodology_strength}
                    </span>
                  </div>
                )}
              </div>
            )}

            {verdict && verdict.warnings.length > 0 && (
              <div className="space-y-2 pt-1">
                {verdict.warnings.map((warn, idx) => (
                  <div
                    key={idx}
                    className="flex items-start gap-2 rounded-lg border border-[var(--amber-border)] bg-[var(--amber-soft)] px-3 py-2 text-xs leading-relaxed text-[var(--amber)]"
                  >
                    <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--amber)]" />
                    <span>{warn}</span>
                  </div>
                ))}
              </div>
            )}
          </section>
        )}
      </motion.div>
    </AnimatePresence>
  );
}
