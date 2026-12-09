import { useMemo, useState } from "react";
import { motion } from "framer-motion";
import {
  VERDICT_META,
  type EvidenceVerdict,
  type ExtractedClaim,
  type Verdict,
} from "../lib/api";

interface ClaimsSidebarProps {
  claims: ExtractedClaim[];
  verdicts: EvidenceVerdict[];
  selectedClaimId: string | null;
  onSelectClaim: (claimId: string) => void;
}

type FilterKey = "ALL" | "SUPPORTED" | "MISATTRIBUTED" | "UNVERIFIABLE";

const FILTERS: { key: FilterKey; label: string }[] = [
  { key: "ALL", label: "All" },
  { key: "SUPPORTED", label: "Supported" },
  { key: "MISATTRIBUTED", label: "Misattributed" },
  { key: "UNVERIFIABLE", label: "Unverifiable" },
];

function matchesFilter(verdict: Verdict | undefined, filter: FilterKey): boolean {
  if (filter === "ALL") return true;
  if (!verdict) return filter === "UNVERIFIABLE";
  if (filter === "SUPPORTED") return verdict === "SUPPORTED";
  if (filter === "MISATTRIBUTED") return verdict === "MISATTRIBUTED";
  return verdict === "UNVERIFIABLE";
}

const listVariants = {
  hidden: { opacity: 0 },
  show: {
    opacity: 1,
    transition: {
      staggerChildren: 0.035,
    },
  },
};

const rowVariants = {
  hidden: { opacity: 0, y: 6 },
  show: {
    opacity: 1,
    y: 0,
    transition: { duration: 0.24, ease: [0.22, 1, 0.36, 1] as const },
  },
};

function verdictGlyphAndColor(verdict: Verdict): { glyph: string; textClass: string } {
  switch (verdict) {
    case "SUPPORTED":
      return { glyph: "✓", textClass: "text-[var(--emerald)]" };
    case "OVERGENERALIZED":
      return { glyph: "▲", textClass: "text-[var(--amber)]" };
    case "CONTRADICTED":
    case "MISATTRIBUTED":
    case "RETRACTED":
      return { glyph: "✕", textClass: "text-[var(--crimson)]" };
    default:
      return { glyph: "—", textClass: "text-[var(--text-muted)]" };
  }
}

export function ClaimsSidebar({
  claims,
  verdicts,
  selectedClaimId,
  onSelectClaim,
}: ClaimsSidebarProps) {
  const [activeFilter, setActiveFilter] = useState<FilterKey>("ALL");

  const verdictMap = useMemo(() => {
    const map = new Map<string, EvidenceVerdict>();
    for (const v of verdicts) {
      map.set(v.claim_id, v);
    }
    return map;
  }, [verdicts]);

  const counts = useMemo(() => {
    const out: Record<FilterKey, number> = {
      ALL: claims.length,
      SUPPORTED: 0,
      MISATTRIBUTED: 0,
      UNVERIFIABLE: 0,
    };
    for (const c of claims) {
      const v = verdictMap.get(c.claim_id)?.verdict;
      if (matchesFilter(v, "SUPPORTED")) out.SUPPORTED += 1;
      if (matchesFilter(v, "MISATTRIBUTED")) out.MISATTRIBUTED += 1;
      if (matchesFilter(v, "UNVERIFIABLE")) out.UNVERIFIABLE += 1;
    }
    return out;
  }, [claims, verdictMap]);

  const filteredClaims = useMemo(
    () => claims.filter((c) => matchesFilter(verdictMap.get(c.claim_id)?.verdict, activeFilter)),
    [claims, verdictMap, activeFilter]
  );

  return (
    <aside className="flex h-full min-h-0 flex-col bg-[var(--bg-paper)] text-[var(--text-ink)]">
      <div className="shrink-0 border-b border-[var(--border-hairline)] px-4 py-3.5">
        <div className="flex items-center justify-between">
          <span className="font-mono text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--text-muted)]">
            Extracted claims
          </span>
          <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
            {filteredClaims.length} / {claims.length}
          </span>
        </div>

        <div className="mt-3 flex flex-wrap gap-1">
          {FILTERS.map((f) => {
            const isActive = activeFilter === f.key;
            return (
              <button
                key={f.key}
                type="button"
                onClick={() => setActiveFilter(f.key)}
                className={`relative inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] font-medium transition-colors duration-150 ${
                  isActive
                    ? "text-[var(--text-ink)]"
                    : "text-[var(--text-muted)] hover:text-[var(--text-ink)]"
                }`}
              >
                {isActive && (
                  <motion.span
                    layoutId="activeClaimFilter"
                    transition={{ type: "spring", stiffness: 460, damping: 36 }}
                    className="absolute inset-0 rounded-lg bg-[var(--bg-card)] ring-1 ring-[var(--border-hairline)]"
                  />
                )}
                <span className="relative z-10">{f.label}</span>
                <span className="relative z-10 font-mono text-[10px] text-[var(--text-muted)]">
                  {counts[f.key]}
                </span>
              </button>
            );
          })}
        </div>
      </div>

      <div className="flex-1 overflow-y-auto">
        {filteredClaims.length === 0 ? (
          <div className="px-5 py-12 text-center text-xs text-[var(--text-muted)]">
            No claims under this filter.
          </div>
        ) : (
          <motion.div
            key={activeFilter}
            variants={listVariants}
            initial="hidden"
            animate="show"
            className="divide-y divide-[var(--border-hairline)]"
          >
            {filteredClaims.map((claim, idx) => {
              const verdictObj = verdictMap.get(claim.claim_id);
              const verdict: Verdict = verdictObj?.verdict ?? "UNVERIFIABLE";
              const meta = VERDICT_META[verdict];
              const isSelected = claim.claim_id === selectedClaimId;
              const hasDrift = verdictObj && verdictObj.drift_severity !== "NONE";

              return (
                <motion.button
                  key={claim.claim_id}
                  variants={rowVariants}
                  type="button"
                  onClick={() => onSelectClaim(claim.claim_id)}
                  className={`group relative w-full px-4 py-3.5 text-left transition-colors duration-150 ${
                    isSelected
                      ? "bg-[var(--bg-card)]"
                      : "hover:bg-[var(--bg-subtle)]/70"
                  }`}
                >
                  {isSelected && (
                    <motion.div
                      layoutId="activeClaim"
                      transition={{ type: "spring", stiffness: 460, damping: 36 }}
                      className="absolute inset-y-0 left-0 w-[3px] rounded-r"
                      style={{ backgroundColor: meta.accentHex }}
                    />
                  )}

                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 font-mono text-[11px]">
                      <span className="text-[var(--text-faint)]">
                        {String(idx + 1).padStart(2, "0")}
                      </span>
                      {(() => {
                        const vg = verdictGlyphAndColor(verdict);
                        return (
                          <span className={`inline-flex items-center gap-1 font-semibold ${vg.textClass}`}>
                            <span aria-hidden="true">{vg.glyph}</span>
                            <span>{meta.label}</span>
                          </span>
                        );
                      })()}
                    </div>

                    <span className="font-mono text-[10px] text-[var(--text-muted)]">
                      {claim.source_span.bbox
                        ? `P.${String(claim.source_span.bbox.page).padStart(2, "0")}`
                        : claim.claim_id}
                    </span>
                  </div>

                  <p
                    className={`mt-2 line-clamp-3 text-[13px] leading-[1.48] transition-colors ${
                      isSelected
                        ? "font-medium text-[var(--text-ink)]"
                        : "text-[var(--text-muted)] group-hover:text-[var(--text-ink)]"
                    }`}
                  >
                    {claim.text}
                  </p>

                  <div className="mt-2 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 font-mono text-[10px] text-[var(--text-muted)]">
                    <span>
                      {claim.claim_type === "OWN_FINDING"
                        ? "OWN"
                        : claim.claim_type === "CITED_CLAIM"
                          ? "CITED"
                          : "METHOD"}
                    </span>
                    {claim.cited_ref_labels.slice(0, 2).map((ref) => (
                      <span key={ref}>· {ref}</span>
                    ))}
                    {hasDrift && (
                      <span className="font-semibold text-[var(--amber)]">· ▲ DRIFT</span>
                    )}
                  </div>
                </motion.button>
              );
            })}
          </motion.div>
        )}
      </div>
    </aside>
  );
}
