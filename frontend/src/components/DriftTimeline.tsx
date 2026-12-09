import { AnimatePresence, motion } from "framer-motion";
import type { DriftSeverity, DriftStep } from "../lib/api";

interface DriftTimelineProps {
  driftSeverity: DriftSeverity;
  timeline: DriftStep[];
}

const SEVERITY_META: Record<DriftSeverity, { label: string; badgeClass: string }> = {
  NONE: {
    label: "Fidelity preserved",
    badgeClass: "border-[var(--emerald-border)] bg-[var(--emerald-soft)] text-[var(--emerald)]",
  },
  MINOR_EXAGGERATION: {
    label: "Minor exaggeration",
    badgeClass: "border-[var(--amber-border)] bg-[var(--amber-soft)] text-[var(--amber)]",
  },
  MAJOR_DISTORTION: {
    label: "Major distortion",
    badgeClass: "border-[var(--amber-border)] bg-[var(--amber-soft)] text-[var(--amber)] font-semibold",
  },
  REVERSAL: {
    label: "Claim reversal",
    badgeClass: "border-[var(--crimson-border)] bg-[var(--crimson-soft)] text-[var(--crimson)]",
  },
};

function hedgeStyle(level: string): { code: string; className: string } {
  const normalized = level.toLowerCase();
  if (normalized.includes("caut")) {
    return {
      code: "CAUTIOUS",
      className: "border-[var(--emerald-border)] bg-[var(--emerald-soft)] text-[var(--emerald)]",
    };
  }
  if (normalized.includes("abs")) {
    return {
      code: "ABSOLUTE",
      className: "border-[var(--crimson-border)] bg-[var(--crimson-soft)] text-[var(--crimson)]",
    };
  }
  return {
    code: "MODERATE",
    className: "border-[var(--amber-border)] bg-[var(--amber-soft)] text-[var(--amber)]",
  };
}

export function DriftTimeline({ driftSeverity, timeline }: DriftTimelineProps) {
  const severity = SEVERITY_META[driftSeverity] ?? SEVERITY_META.NONE;
  const chronological = [...(timeline ?? [])].sort((a, b) => b.hop - a.hop);
  const timelineKey = `${driftSeverity}-${chronological.map((s) => `${s.paper_id}:${s.hop}`).join("|")}`;

  return (
    <AnimatePresence mode="wait">
      <motion.div
        key={timelineKey}
        initial={{ opacity: 0, y: 4 }}
        animate={{ opacity: 1, y: 0 }}
        exit={{ opacity: 0, y: -4 }}
        transition={{ duration: 0.16 }}
        className="divide-y divide-[var(--border-hairline)] bg-[var(--bg-paper)] text-[var(--text-ink)]"
      >
        <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
          <div>
            <span className="text-xs font-semibold text-[var(--text-ink)]">
              Citation history (hop by hop)
            </span>
            <p className="mt-0.5 text-xs text-[var(--text-muted)]">
              Chronological evolution from primary evidence to this manuscript
            </p>
          </div>

          <span
            className={`font-mono text-[11px] font-semibold ${
              driftSeverity === "NONE"
                ? "text-[var(--emerald)]"
                : driftSeverity === "REVERSAL"
                  ? "text-[var(--crimson)]"
                  : "text-[var(--amber)]"
            }`}
          >
            {driftSeverity === "NONE" ? "✓" : driftSeverity === "REVERSAL" ? "✕" : "▲"}{" "}
            {severity.label}
          </span>
        </div>

        {chronological.length === 0 ? (
          <div className="px-6 py-12 text-center text-xs text-[var(--text-muted)]">
            No intermediate hops or semantic drift were recorded for this claim.
          </div>
        ) : (
          <div className="p-5">
            <div className="relative space-y-6 pl-8">
              <motion.div
                initial={{ scaleY: 0 }}
                animate={{ scaleY: 1 }}
                transition={{ duration: 0.45, ease: [0.22, 1, 0.36, 1] }}
                className="absolute bottom-3 left-[11px] top-3 w-px origin-top bg-[var(--border-strong)]"
              />

              {chronological.map((step, idx) => {
                const hedge = hedgeStyle(step.hedge_level);
                const isOrigin = idx === 0 && step.hop > 0;
                const isAudited = step.hop === 0;

                return (
                  <motion.div
                    key={`${step.paper_id}-${step.hop}`}
                    initial={{ opacity: 0, y: 8 }}
                    animate={{ opacity: 1, y: 0 }}
                    transition={{
                      delay: 0.06 + idx * 0.07,
                      duration: 0.24,
                      ease: [0.22, 1, 0.36, 1],
                    }}
                    className="relative"
                  >
                    <span
                      className={`absolute -left-8 top-1 flex h-[22px] w-[22px] items-center justify-center rounded-full border font-mono text-[9px] font-semibold ${
                        isOrigin
                          ? "border-[var(--emerald)] bg-[var(--emerald)] text-white"
                          : isAudited
                            ? "border-[var(--cobalt)] bg-[var(--cobalt)] text-white"
                            : "border-[var(--border-strong)] bg-[var(--bg-card)] text-[var(--text-muted)]"
                      }`}
                    >
                      H{step.hop}
                    </span>

                    <div className="space-y-2 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-card)] p-3.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2 font-mono text-[10px]">
                          <span className="font-medium text-[var(--text-ink)]">
                            {isAudited
                              ? "HOP 0 · AUDITED PAPER"
                              : isOrigin
                                ? `HOP ${step.hop} · PRIMARY EVIDENCE`
                                : `HOP ${step.hop} · INTERMEDIATE CITATION`}
                          </span>
                          {step.year && (
                            <span className="text-[var(--text-muted)]">· {step.year}</span>
                          )}
                        </div>

                        <span
                          className={`font-mono text-[10px] font-semibold ${
                            hedge.code === "CAUTIOUS"
                              ? "text-[var(--emerald)]"
                              : hedge.code === "ABSOLUTE"
                                ? "text-[var(--crimson)]"
                                : "text-[var(--amber)]"
                          }`}
                        >
                          TONE / {hedge.code}
                        </span>
                      </div>

                      <p className="font-sans text-sm font-medium leading-snug text-[var(--text-ink)]">
                        {step.paper_title}
                      </p>

                      <blockquote className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] px-3.5 py-2.5 text-[13px] leading-relaxed text-[var(--text-ink)]">
                        &ldquo;{step.statement_in_paper}&rdquo;
                      </blockquote>

                      {step.distortion_note && (
                        <p className="font-sans text-xs leading-relaxed text-[var(--text-muted)]">
                          <span className="font-mono text-[10px] font-medium uppercase tracking-wider text-[var(--accent-amber-text)]">
                            Note:{" "}
                          </span>
                          {step.distortion_note}
                        </p>
                      )}
                    </div>
                  </motion.div>
                );
              })}
            </div>
          </div>
        )}
      </motion.div>
    </AnimatePresence>
  );
}
