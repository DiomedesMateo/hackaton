import { useState } from "react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  Copy,
  Download,
  HelpCircle,
  MinusCircle,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { useLanguage } from "../i18n/LanguageContext";
import {
  getExportUrl,
  type DatasetProfile,
  type EffectSizeAudit,
  type ForensicAudit,
  type GroundingAudit,
  type RecommendationDecision,
  type RetractionAudit,
  type ReviewResult,
  type StatisticalAudit,
  type TableTextAudit,
} from "../lib/api";

interface DossierViewProps {
  review: ReviewResult;
  onSelectClaim?: (claimId: string) => void;
}

function recommendationClass(decision: RecommendationDecision): string {
  switch (decision) {
    case "Accept":
      return "border-[var(--emerald-border)] bg-[var(--emerald-soft)] text-[var(--emerald)]";
    case "Minor revision":
      return "border-[var(--amber-border)] bg-[var(--amber-soft)] text-[var(--amber)]";
    case "Major revision":
      return "border-[var(--amber-border)] bg-[var(--amber-soft)] text-[var(--amber)]";
    case "Reject":
      return "border-[var(--crimson-border)] bg-[var(--crimson-soft)] text-[var(--crimson)]";
  }
}

function ForensicIntegrityCard({
  audit,
  statisticalAudit,
  datasetProfiles,
  groundingAudit,
  retractionAudit,
  tableTextAudit,
  effectSizeAudit,
  isEn,
}: {
  audit?: ForensicAudit | null;
  statisticalAudit?: StatisticalAudit | null;
  datasetProfiles?: DatasetProfile[];
  groundingAudit?: GroundingAudit | null;
  retractionAudit?: RetractionAudit | null;
  tableTextAudit?: TableTextAudit | null;
  effectSizeAudit?: EffectSizeAudit | null;
  isEn: boolean;
}) {
  const [copiedHash, setCopiedHash] = useState(false);
  const [expanded, setExpanded] = useState(
    Boolean(audit?.alerts.some((a) => a.severity !== "low"))
  );
  const [statsExpanded, setStatsExpanded] = useState(false);
  const [retractExpanded, setRetractExpanded] = useState(false);
  const [tableTextExpanded, setTableTextExpanded] = useState(false);
  const [effectExpanded, setEffectExpanded] = useState(false);

  const alerts = audit?.alerts ?? [];
  const alertCount = alerts.length;
  const hasHigh = alerts.some((a) => a.severity === "high");
  const hasMedium = alerts.some((a) => a.severity === "medium");
  const sha256 = audit?.sha256 ?? "";
  const isHashCopyable =
    Boolean(sha256) && sha256 !== "unavailable" && sha256 !== "not_applicable";

  const shortHash =
    sha256 === "not_applicable"
      ? isEn
        ? "DOI / metadata only"
        : "Solo DOI / metadatos"
      : sha256 === "unavailable" || !sha256
        ? "unavailable"
        : `${sha256.slice(0, 12)}…${sha256.slice(-8)}`;

  const handleCopyHash = async () => {
    if (!isHashCopyable) return;
    try {
      await navigator.clipboard.writeText(sha256);
      setCopiedHash(true);
      window.setTimeout(() => setCopiedHash(false), 1800);
    } catch {
      // Clipboard API unavailable
    }
  };

  const statusBadgeClass =
    (audit?.clean ?? true) && alertCount === 0
      ? "border-[var(--emerald-border)] bg-[var(--emerald-soft)] text-[var(--emerald)]"
      : hasHigh
        ? "border-[var(--crimson-border)] bg-[var(--crimson-soft)] text-[var(--crimson)]"
        : hasMedium
          ? "border-[var(--amber-border)] bg-[var(--amber-soft)] text-[var(--amber)]"
          : "border-[var(--border-hairline)] bg-[var(--bg-subtle)] text-[var(--text-muted)]";

  const statusLabel =
    alertCount === 0
      ? isEn
        ? "Clean"
        : "Limpio"
      : `${alertCount} ${alertCount === 1 ? (isEn ? "alert" : "alerta") : isEn ? "alerts" : "alertas"}`;

  const alertSeverityClass = (sev: "low" | "medium" | "high") => {
    if (sev === "high") {
      return "border-[var(--crimson-border)] bg-[var(--crimson-soft)] text-[var(--crimson)]";
    }
    if (sev === "medium") {
      return "border-[var(--amber-border)] bg-[var(--amber-soft)] text-[var(--amber)]";
    }
    return "border-[var(--border-hairline)] bg-[var(--bg-paper)] text-[var(--text-muted)]";
  };

  const statAlerts = statisticalAudit?.alerts ?? [];
  const statHasHigh = statAlerts.some((a) => a.severity === "high");
  const statHasMedium = statAlerts.some((a) => a.severity === "medium");
  const statBadgeCls =
    statAlerts.length === 0
      ? "border-[var(--emerald-border)] bg-[var(--emerald-soft)] text-[var(--emerald)]"
      : statHasHigh
        ? "border-[var(--crimson-border)] bg-[var(--crimson-soft)] text-[var(--crimson)]"
        : statHasMedium
          ? "border-[var(--amber-border)] bg-[var(--amber-soft)] text-[var(--amber)]"
          : "border-[var(--border-hairline)] bg-[var(--bg-subtle)] text-[var(--text-muted)]";

  const validDatasets = datasetProfiles ?? [];
  const verifiedTotal = groundingAudit
    ? groundingAudit.verified_count + groundingAudit.autocorrected_count
    : 0;

  return (
    <section className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)] p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldCheck
            className={`h-4 w-4 ${
              hasHigh || statHasHigh
                ? "text-[var(--crimson)]"
                : hasMedium || statHasMedium
                  ? "text-[var(--amber)]"
                  : "text-[var(--emerald)]"
            }`}
          />
          <h3 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-[var(--text-ink)]">
            {isEn ? "Forensic Integrity & Security" : "Integridad Forense y Seguridad"}
          </h3>
        </div>

        {audit && (
          <span
            className={`rounded border px-2 py-0.5 font-mono text-[10px] font-semibold ${statusBadgeClass}`}
          >
            {statusLabel}
          </span>
        )}
      </div>

      {audit && (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] px-3 py-2">
          <div className="min-w-0 font-mono text-[11px] text-[var(--text-muted)]">
            <span>SHA-256: </span>
            <strong title={sha256} className="font-semibold text-[var(--text-ink)]">
              {shortHash}
            </strong>
            {Object.keys(audit.supplementary_hashes ?? {}).length > 0 && (
              <span className="ml-2 text-[10px] text-[var(--text-muted)]">
                · +{Object.keys(audit.supplementary_hashes).length}{" "}
                {isEn ? "supplement(s)" : "suplemento(s)"}
              </span>
            )}
          </div>

          {isHashCopyable && (
            <button
              type="button"
              onClick={() => void handleCopyHash()}
              title={isEn ? "Copy full SHA-256" : "Copiar SHA-256 completo"}
              className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-[10px] font-medium transition-colors ${
                copiedHash
                  ? "border-[var(--emerald-border)] bg-[var(--emerald-soft)] text-[var(--emerald)]"
                  : "border-[var(--border-hairline)] bg-[var(--bg-card)] text-[var(--text-muted)] hover:border-[var(--cobalt)] hover:text-[var(--cobalt)]"
              }`}
            >
              {copiedHash ? (
                <>
                  <Check className="h-3 w-3" />
                  <span>{isEn ? "Copied" : "Copiado"}</span>
                </>
              ) : (
                <>
                  <Copy className="h-3 w-3" />
                  <span>{isEn ? "Copy" : "Copiar"}</span>
                </>
              )}
            </button>
          )}
        </div>
      )}

      {(statisticalAudit ||
        tableTextAudit ||
        effectSizeAudit ||
        validDatasets.length > 0 ||
        groundingAudit ||
        retractionAudit) && (
        <div className="mt-2.5 space-y-2">
          {statisticalAudit && (
            <div className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] px-3 py-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[11px] font-medium text-[var(--text-ink)]">
                  {isEn ? "Statistical verification" : "Verificación estadística"}{" "}
                  <span className="font-mono text-[10px] text-[var(--text-muted)]">
                    ({statisticalAudit.checked_count}{" "}
                    {isEn ? "checks" : "pruebas"})
                  </span>
                </span>
                <div className="flex items-center gap-1.5">
                  <span
                    className={`rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold ${statBadgeCls}`}
                  >
                    {statAlerts.length === 0
                      ? isEn
                        ? "Clean"
                        : "Limpia"
                      : `${statAlerts.length} ${statAlerts.length === 1 ? (isEn ? "alert" : "alerta") : isEn ? "alerts" : "alertas"}`}
                  </span>
                  {statAlerts.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setStatsExpanded((v) => !v)}
                      className="rounded p-0.5 text-[var(--cobalt)] hover:bg-[var(--cobalt-soft)]"
                      title={isEn ? "Toggle statistical details" : "Ver detalle estadístico"}
                    >
                      <ChevronDown
                        className={`h-3.5 w-3.5 transition-transform ${statsExpanded ? "rotate-180" : ""}`}
                      />
                    </button>
                  )}
                </div>
              </div>

              {statsExpanded && statAlerts.length > 0 && (
                <div className="mt-2 space-y-1.5 border-t border-[var(--border-hairline)] pt-2 font-mono text-[10px]">
                  {statAlerts.map((sa, idx) => (
                    <div
                      key={`stat-${idx}`}
                      className={`rounded border px-2 py-1.5 ${alertSeverityClass(sa.severity)}`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-1 font-semibold uppercase">
                        <span>
                          {sa.type} · {sa.severity}
                        </span>
                        {sa.location && <span className="opacity-80">{sa.location}</span>}
                      </div>
                      {(sa.reported_value || sa.computed_value) && (
                        <div className="mt-0.5 text-[10px] text-[var(--text-ink)]">
                          {isEn ? "Reported" : "Reportado"}:{" "}
                          <strong>{sa.reported_value ?? "—"}</strong> ·{" "}
                          {isEn ? "Computed" : "Calculado"}:{" "}
                          <strong>{sa.computed_value ?? "—"}</strong>
                        </div>
                      )}
                      <p className="mt-0.5 font-sans text-[11px] leading-snug text-[var(--text-ink)]">
                        {sa.detail}
                      </p>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {validDatasets.length > 0 && (
            <div className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] px-3 py-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[11px] font-medium text-[var(--text-ink)]">
                  {isEn ? "Data profiling" : "Perfilado de datos"}
                </span>
                <div className="flex flex-wrap justify-end gap-1.5 font-mono text-[10px]">
                  {validDatasets.map((dp, i) => (
                    <span
                      key={`${dp.filename}-${i}`}
                      className={`rounded border px-1.5 py-0.5 ${
                        dp.error
                          ? "border-[var(--amber-border)] bg-[var(--amber-soft)] text-[var(--amber)]"
                          : "border-[var(--cobalt-border)] bg-[var(--cobalt-soft)] text-[var(--cobalt)]"
                      }`}
                    >
                      {dp.filename}:{" "}
                      {dp.error
                        ? dp.error
                        : `${dp.row_count} ${isEn ? "rows" : "filas"} · ${dp.column_count} cols`}
                    </span>
                  ))}
                </div>
              </div>
            </div>
          )}

          {groundingAudit && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] px-3 py-2">
              <span className="text-[11px] font-medium text-[var(--text-ink)]">
                {isEn ? "Traceability (Grounding)" : "Trazabilidad (Grounding)"}
              </span>
              <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px]">
                <span
                  className={`rounded border px-1.5 py-0.5 font-semibold ${
                    groundingAudit.unverified_count === 0
                      ? "border-[var(--emerald-border)] bg-[var(--emerald-soft)] text-[var(--emerald)]"
                      : "border-[var(--amber-border)] bg-[var(--amber-soft)] text-[var(--amber)]"
                  }`}
                >
                  {verifiedTotal}/{groundingAudit.checked_references}{" "}
                  {isEn ? "citations verified" : "citas verificadas"}
                </span>
                {groundingAudit.autocorrected_count > 0 && (
                  <span className="rounded border border-[var(--cobalt-border)] bg-[var(--cobalt-soft)] px-1.5 py-0.5 text-[var(--cobalt)]">
                    {groundingAudit.autocorrected_count}{" "}
                    {isEn ? "autocorrected" : "autocorregidas"}
                  </span>
                )}
                {groundingAudit.unverified_count > 0 && (
                  <span className="rounded border border-[var(--crimson-border)] bg-[var(--crimson-soft)] px-1.5 py-0.5 text-[var(--crimson)]">
                    {groundingAudit.unverified_count}{" "}
                    {isEn ? "unverified" : "sin verificar"}
                  </span>
                )}
              </div>
            </div>
          )}

          {retractionAudit && (
            <div className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] px-3 py-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[11px] font-medium text-[var(--text-ink)]">
                  {isEn ? "Retractions (OpenAlex/Crossref)" : "Retractaciones (OpenAlex/Crossref)"}{" "}
                  <span className="font-mono text-[10px] text-[var(--text-muted)]">
                    ({retractionAudit.checked_dois} DOIs)
                  </span>
                </span>
                <div className="flex items-center gap-1.5">
                  <span
                    className={`rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold ${
                      retractionAudit.retracted_count > 0
                        ? "border-[var(--crimson-border)] bg-[var(--crimson-soft)] text-[var(--crimson)]"
                        : retractionAudit.concern_count > 0
                          ? "border-[var(--amber-border)] bg-[var(--amber-soft)] text-[var(--amber)]"
                          : "border-[var(--emerald-border)] bg-[var(--emerald-soft)] text-[var(--emerald)]"
                    }`}
                  >
                    {retractionAudit.retracted_count > 0
                      ? `${retractionAudit.retracted_count} ${isEn ? "retracted" : "retractadas"}`
                      : retractionAudit.concern_count > 0
                        ? `${retractionAudit.concern_count} ${isEn ? "concern(s)" : "preocupación"}`
                        : isEn
                          ? "0 retractions"
                          : "0 retractaciones"}
                  </span>
                  {(retractionAudit.retracted_count > 0 || retractionAudit.concern_count > 0) && (
                    <button
                      type="button"
                      onClick={() => setRetractExpanded((v) => !v)}
                      className="rounded p-0.5 text-[var(--cobalt)] hover:bg-[var(--cobalt-soft)]"
                      title={isEn ? "Show flagged DOIs" : "Ver DOIs marcados"}
                    >
                      <ChevronDown
                        className={`h-3.5 w-3.5 transition-transform ${retractExpanded ? "rotate-180" : ""}`}
                      />
                    </button>
                  )}
                </div>
              </div>

              {retractExpanded && (
                <div className="mt-2 space-y-1.5 border-t border-[var(--border-hairline)] pt-2 font-mono text-[10px]">
                  {retractionAudit.records
                    .filter((r) => r.status === "retracted" || r.status === "expression_of_concern")
                    .map((rec, idx) => (
                      <div
                        key={`${rec.doi}-${idx}`}
                        className={`rounded border px-2 py-1.5 ${
                          rec.status === "retracted"
                            ? "border-[var(--crimson-border)] bg-[var(--crimson-soft)] text-[var(--crimson)]"
                            : "border-[var(--amber-border)] bg-[var(--amber-soft)] text-[var(--amber)]"
                        }`}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-1 font-semibold uppercase">
                          <span>
                            {rec.status} · {rec.source}
                          </span>
                          <span>DOI:{rec.doi}</span>
                        </div>
                        {rec.title && (
                          <p className="mt-0.5 font-sans text-[11px] text-[var(--text-ink)]">
                            {rec.title}
                          </p>
                        )}
                      </div>
                    ))}
                </div>
              )}
            </div>
          )}
          {tableTextAudit && (
            <div className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] px-3 py-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[11px] font-medium text-[var(--text-ink)]">
                  {isEn ? "Table–Text consistency" : "Consistencia Texto–Tablas"}{" "}
                  <span className="font-mono text-[10px] text-[var(--text-muted)]">
                    ({tableTextAudit.checked_claims} {isEn ? "checks" : "comparaciones"})
                  </span>
                </span>
                <div className="flex items-center gap-1.5">
                  <span
                    className={`rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold ${
                      tableTextAudit.alerts.length === 0
                        ? "border-[var(--emerald-border)] bg-[var(--emerald-soft)] text-[var(--emerald)]"
                        : tableTextAudit.alerts.some((a) => a.severity === "high")
                          ? "border-[var(--crimson-border)] bg-[var(--crimson-soft)] text-[var(--crimson)]"
                          : "border-[var(--amber-border)] bg-[var(--amber-soft)] text-[var(--amber)]"
                    }`}
                  >
                    {tableTextAudit.alerts.length === 0
                      ? isEn
                        ? "Clean"
                        : "Limpio"
                      : `${tableTextAudit.alerts.length} ${tableTextAudit.alerts.length === 1 ? (isEn ? "alert" : "alerta") : isEn ? "alerts" : "alertas"}`}
                  </span>
                  {tableTextAudit.alerts.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setTableTextExpanded((v) => !v)}
                      className="rounded p-0.5 text-[var(--cobalt)] hover:bg-[var(--cobalt-soft)]"
                      title={isEn ? "Toggle table-text details" : "Ver detalle texto-tablas"}
                    >
                      <ChevronDown
                        className={`h-3.5 w-3.5 transition-transform ${tableTextExpanded ? "rotate-180" : ""}`}
                      />
                    </button>
                  )}
                </div>
              </div>

              {tableTextExpanded && tableTextAudit.alerts.length > 0 && (
                <div className="mt-2 space-y-1.5 border-t border-[var(--border-hairline)] pt-2 font-mono text-[10px]">
                  {tableTextAudit.alerts.map((ta, idx) => (
                    <div
                      key={`tt-${idx}`}
                      className={`rounded border px-2 py-1.5 ${alertSeverityClass(ta.severity)}`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-1 font-semibold uppercase">
                        <span>
                          {ta.type} · {ta.severity}
                        </span>
                        <span>
                          {ta.text_location ?? "Text"} ↔ {ta.table_location ?? "Table"}
                        </span>
                      </div>
                      {(ta.reported_in_text || ta.found_in_table) && (
                        <div className="mt-0.5 text-[10px] text-[var(--text-ink)]">
                          {isEn ? "Text" : "Texto"}: <strong>{ta.reported_in_text ?? "—"}</strong> ·{" "}
                          {isEn ? "Table" : "Tabla"}: <strong>{ta.found_in_table ?? "—"}</strong>
                        </div>
                      )}
                      <p className="mt-0.5 font-sans text-[11px] leading-snug text-[var(--text-ink)]">
                        {ta.detail}
                      </p>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {effectSizeAudit && (
            <div className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] px-3 py-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[11px] font-medium text-[var(--text-ink)]">
                  {isEn ? "Effect sizes" : "Tamaños de efecto"}
                </span>
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="rounded border border-[var(--border-hairline)] bg-[var(--bg-card)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--text-muted)]">
                    {effectSizeAudit.results.length} {isEn ? "computed" : "calculados"}
                  </span>
                  {effectSizeAudit.results.some((r) => r.significant_but_trivial) && (
                    <span className="rounded border border-[var(--crimson-border)] bg-[var(--crimson-soft)] px-1.5 py-0.5 font-mono text-[10px] font-semibold text-[var(--crimson)]">
                      {effectSizeAudit.results.filter((r) => r.significant_but_trivial).length}{" "}
                      {isEn ? "sig. but trivial" : "sig. pero trivial"}
                    </span>
                  )}
                  {effectSizeAudit.results.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setEffectExpanded((v) => !v)}
                      className="rounded p-0.5 text-[var(--cobalt)] hover:bg-[var(--cobalt-soft)]"
                      title={isEn ? "Toggle effect size details" : "Ver detalle de tamaños de efecto"}
                    >
                      <ChevronDown
                        className={`h-3.5 w-3.5 transition-transform ${effectExpanded ? "rotate-180" : ""}`}
                      />
                    </button>
                  )}
                </div>
              </div>

              {effectExpanded && effectSizeAudit.results.length > 0 && (
                <div className="mt-2 space-y-1.5 border-t border-[var(--border-hairline)] pt-2 font-mono text-[10px]">
                  {effectSizeAudit.results.map((es, idx) => (
                    <div
                      key={`es-${idx}`}
                      className={`rounded border px-2 py-1.5 ${
                        es.significant_but_trivial
                          ? "border-[var(--crimson-border)] bg-[var(--crimson-soft)] text-[var(--crimson)]"
                          : "border-[var(--border-hairline)] bg-[var(--bg-card)] text-[var(--text-muted)]"
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-1 font-semibold uppercase">
                        <span>
                          {es.effect_type} = {es.value ?? "—"} ({es.interpretation})
                        </span>
                        <span>{es.claim_or_location}</span>
                      </div>
                      {es.significant_but_trivial && (
                        <span className="mt-0.5 inline-block rounded border border-[var(--crimson-border)] bg-[var(--bg-card)] px-1.5 py-0.5 text-[9px] font-semibold uppercase text-[var(--crimson)]">
                          {isEn ? "Statistically significant but trivial" : "Significativo pero trivial"}
                        </span>
                      )}
                      <p className="mt-0.5 font-sans text-[11px] leading-snug text-[var(--text-ink)]">
                        {es.detail}
                      </p>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {alertCount > 0 && (
        <div className="mt-3 border-t border-[var(--border-hairline)] pt-2.5">
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="flex w-full items-center justify-between font-mono text-[10px] font-semibold uppercase tracking-wider text-[var(--cobalt)] hover:underline"
          >
            <span>
              {expanded
                ? isEn
                  ? "Hide forensic alerts"
                  : "Ocultar alertas forenses"
                : isEn
                  ? `Inspect ${alertCount} forensic alert(s)`
                  : `Ver ${alertCount} alerta(s) forenses`}
            </span>
            <ChevronDown
              className={`h-3.5 w-3.5 transition-transform ${expanded ? "rotate-180" : ""}`}
            />
          </button>

          {expanded && (
            <div className="mt-2.5 space-y-2 font-mono text-[11px]">
              {alerts.map((alert, idx) => (
                <div
                  key={`${alert.type}-${idx}`}
                  className={`rounded border px-2.5 py-2 ${alertSeverityClass(alert.severity)}`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-1.5 text-[10px] font-semibold uppercase">
                    <span>
                      {alert.type} · {alert.severity}
                    </span>
                    {alert.location && <span className="opacity-80">{alert.location}</span>}
                  </div>
                  <p className="mt-1 font-sans text-xs leading-snug text-[var(--text-ink)]">
                    {alert.detail}
                  </p>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}

export function DossierView({ review, onSelectClaim }: DossierViewProps) {
  const { language, t } = useLanguage();
  const isEn = language === "en";
  const dossier = review.dossier;

  if (!dossier) {
    return (
      <div className="p-6 text-center text-xs text-[var(--text-muted)]">
        {t.noneRecorded}
      </div>
    );
  }

  const { recommendation: rec, data_and_code_check: dc, reporting_gaps: gaps } = dossier;

  return (
    <div className="space-y-4 bg-[var(--bg-paper)] p-4 text-[var(--text-ink)] sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] pb-3">
        <div>
          <h2 className="font-display text-base font-semibold text-[var(--text-ink)]">
            {t.dossierTitle}
          </h2>
          <span className="font-mono text-[10px] text-[var(--text-muted)]">
            {review.root_paper?.paper_id ?? review.review_id}
          </span>
        </div>

        <div className="flex items-center gap-1.5">
          <a
            href={getExportUrl(review.review_id, "md")}
            download
            className="inline-flex items-center gap-1 rounded bg-[var(--btn-primary-bg)] px-2.5 py-1 font-mono text-[11px] font-medium text-[var(--btn-primary-text)] transition-colors hover:bg-[var(--btn-primary-hover)]"
          >
            <Download className="h-3 w-3" />
            {t.dossierExportMd}
          </a>
          <a
            href={getExportUrl(review.review_id, "json")}
            download
            className="inline-flex items-center gap-1 rounded border border-[var(--border-hairline)] bg-[var(--bg-card)] px-2 py-1 font-mono text-[11px] text-[var(--text-ink)] transition-colors hover:border-[var(--text-ink)]"
          >
            JSON
          </a>
        </div>
      </div>

      <section className={`rounded-md border p-4 ${recommendationClass(rec.decision)}`}>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <span className="font-mono text-[10px] uppercase tracking-wider opacity-80">
              {t.sec7Recommendation}
            </span>
            <h3 className="mt-0.5 font-display text-xl font-semibold text-[var(--text-ink)]">
              {rec.decision}
            </h3>
          </div>

          <div className="text-right font-mono">
            <span className="block text-[10px] uppercase opacity-75">{t.confidenceLabel}</span>
            <span className="text-sm font-semibold">
              {rec.confidence_level} · {rec.confidence_percent}%
            </span>
          </div>
        </div>
        <p className="mt-2 text-xs leading-relaxed text-[var(--text-ink)]">{rec.justification}</p>
      </section>

      {(review.forensic_audit ||
        review.statistical_audit ||
        review.table_text_audit ||
        review.effect_size_audit ||
        (review.dataset_profiles && review.dataset_profiles.length > 0) ||
        review.grounding_audit ||
        review.retraction_audit) && (
        <ForensicIntegrityCard
          audit={review.forensic_audit}
          statisticalAudit={review.statistical_audit}
          tableTextAudit={review.table_text_audit}
          effectSizeAudit={review.effect_size_audit}
          datasetProfiles={review.dataset_profiles}
          groundingAudit={review.grounding_audit}
          retractionAudit={review.retraction_audit}
          isEn={isEn}
        />
      )}

      <div className="divide-y divide-[var(--border-hairline)] overflow-hidden rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)]">
        <section className="space-y-1.5 p-4">
          <h3 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
            {t.sec1Summary}
          </h3>
          <p className="text-[13px] leading-relaxed text-[var(--text-ink)]">{dossier.summary}</p>
        </section>

        <section className="space-y-1.5 p-4">
          <h3 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
            {t.sec2MainClaims}
          </h3>
          <ol className="list-decimal space-y-1.5 pl-5 text-[13px] leading-relaxed text-[var(--text-ink)]">
            {dossier.main_claims.map((claimText, idx) => (
              <li key={idx}>{claimText}</li>
            ))}
          </ol>
        </section>

        <section className="space-y-2 p-4">
          <h3 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
            {t.sec3EvidenceCheck}
          </h3>
          <div className="divide-y divide-[var(--border-hairline)]">
            {dossier.evidence_check.map((ec) => {
              const glyph =
                ec.verdict === "Verified" || ec.verdict === "Supported"
                  ? "✓"
                  : ec.verdict === "Partially supported"
                    ? "▲"
                    : ec.verdict === "Contradicted" || ec.verdict === "Not supported"
                      ? "✕"
                      : "—";
              const verdictColor =
                ec.verdict === "Verified" || ec.verdict === "Supported"
                  ? "text-[var(--emerald)]"
                  : ec.verdict === "Partially supported"
                    ? "text-[var(--amber)]"
                    : ec.verdict === "Contradicted" || ec.verdict === "Not supported"
                      ? "text-[var(--crimson)]"
                      : "text-[var(--text-muted)]";
              return (
                <div key={ec.claim_id} className="space-y-1.5 py-3 first:pt-1 last:pb-0">
                  <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[11px]">
                    <button
                      type="button"
                      onClick={() => onSelectClaim?.(ec.claim_id)}
                      className="font-medium text-[var(--text-ink)] underline-offset-2 hover:text-[var(--cobalt)] hover:underline"
                    >
                      #{ec.claim_number} · {ec.claim_id}
                    </button>
                    <span className={`font-semibold ${verdictColor}`}>
                      {glyph} {ec.verdict}
                      {ec.audit_verdict &&
                      ec.audit_verdict !== "SUPPORTED" &&
                      ec.audit_verdict !== "CONTRADICTED" &&
                      ec.audit_verdict !== "UNVERIFIABLE"
                        ? ` (${ec.audit_verdict})`
                        : ""}
                    </span>
                  </div>
                  <p className="text-xs font-medium leading-snug text-[var(--text-ink)]">
                    {ec.claim_text}
                  </p>
                  <p className="text-xs leading-relaxed text-[var(--text-muted)]">{ec.rationale}</p>
                  {ec.citations.length > 0 && (
                    <div className="flex flex-wrap gap-x-2 gap-y-0.5 pt-0.5 font-mono text-[10px] text-[var(--text-muted)]">
                      {ec.citations.map((cit, i) => (
                        <span key={i}>
                          {i > 0 ? "/ " : ""}
                          {cit.paper_id}
                          {cit.section ? ` · ${cit.section}` : ""}
                          {cit.page !== null ? ` · p.${cit.page}` : ""}
                          {cit.figure ? ` · ${cit.figure}` : ""}
                          {cit.table ? ` · ${cit.table}` : ""}
                          {cit.file_line ? ` · ${cit.file_line}` : ""}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </section>

        <section className="space-y-3 p-4">
          <h3 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
            {t.sec4DataCode}
          </h3>
          <p className="text-xs text-[var(--text-muted)]">{dc.summary}</p>

          <div className="space-y-2.5 text-xs">
            <div>
              <span className="inline-flex items-center gap-1 font-mono text-[10px] font-semibold uppercase text-[var(--accent-green-text)]">
                <CheckCircle2 className="h-3 w-3" />
                {t.dcVerified} ({dc.verified.length})
              </span>
              {dc.verified.length > 0 ? (
                <ul className="mt-1 space-y-1 pl-4 text-[var(--text-ink)]">
                  {dc.verified.map((it, i) => (
                    <li key={i}>
                      <strong>{it.item}</strong>
                      {it.location && (
                        <span className="ml-1 font-mono text-[10px] text-[var(--text-muted)]">
                          [{it.location}]
                        </span>
                      )}
                      : {it.details}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="mt-0.5 text-[var(--text-muted)]">{t.noneRecorded}</p>
              )}
            </div>

            <div>
              <span className="inline-flex items-center gap-1 font-mono text-[10px] font-semibold uppercase text-[var(--accent-red-text)]">
                <XCircle className="h-3 w-3" />
                {t.dcFailed} ({dc.failed.length})
              </span>
              {dc.failed.length > 0 ? (
                <ul className="mt-1 space-y-1 pl-4 text-[var(--text-ink)]">
                  {dc.failed.map((it, i) => (
                    <li key={i}>
                      <strong>{it.item}</strong>
                      {it.location && (
                        <span className="ml-1 font-mono text-[10px] text-[var(--text-muted)]">
                          [{it.location}]
                        </span>
                      )}
                      : {it.details}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="mt-0.5 text-[var(--text-muted)]">{t.noneRecorded}</p>
              )}
            </div>

            <div>
              <span className="inline-flex items-center gap-1 font-mono text-[10px] font-semibold uppercase text-[var(--text-muted)]">
                <MinusCircle className="h-3 w-3" />
                {t.dcNotRun} ({dc.could_not_be_run.length})
              </span>
              {dc.could_not_be_run.length > 0 ? (
                <ul className="mt-1 space-y-1 pl-4 text-[var(--text-muted)]">
                  {dc.could_not_be_run.map((it, i) => (
                    <li key={i}>
                      <strong className="text-[var(--text-ink)]">{it.item}</strong>
                      {it.location && <span className="ml-1 font-mono text-[10px]">[{it.location}]</span>}:{" "}
                      {it.details}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="mt-0.5 text-[var(--text-muted)]">{t.noneRecorded}</p>
              )}
            </div>
          </div>
        </section>

        <section className="space-y-3 p-4">
          <h3 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
            {t.sec5ReportingGaps}
          </h3>

          <div className="space-y-3 text-xs">
            <div>
              <span className="inline-flex items-center gap-1 font-mono text-[10px] font-semibold uppercase text-[var(--accent-red-text)]">
                <AlertTriangle className="h-3 w-3" />
                {t.gapsDocumented} ({gaps.documented_problems.length})
              </span>
              {gaps.documented_problems.length > 0 ? (
                <ul className="mt-1 list-disc space-y-1 pl-5 text-[var(--text-ink)]">
                  {gaps.documented_problems.map((p, i) => (
                    <li key={i}>{p}</li>
                  ))}
                </ul>
              ) : (
                <p className="mt-0.5 text-[var(--text-muted)]">{t.noneRecorded}</p>
              )}
            </div>

            <div className="border-t border-[var(--border-hairline)] pt-2.5">
              <span className="inline-flex items-center gap-1 font-mono text-[10px] font-semibold uppercase text-[var(--accent-amber-text)]">
                <HelpCircle className="h-3 w-3" />
                {t.gapsMissing} ({gaps.missing_information.length})
              </span>
              {gaps.missing_information.length > 0 ? (
                <ul className="mt-1 list-disc space-y-1 pl-5 text-[var(--text-ink)]">
                  {gaps.missing_information.map((m, i) => (
                    <li key={i}>{m}</li>
                  ))}
                </ul>
              ) : (
                <p className="mt-0.5 text-[var(--text-muted)]">{t.noneRecorded}</p>
              )}
            </div>
          </div>
        </section>

        <section className="space-y-2 p-4">
          <h3 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
            {t.sec6Questions}
          </h3>
          <ol className="list-decimal space-y-1.5 pl-5 text-xs leading-relaxed text-[var(--text-ink)]">
            {dossier.questions_for_authors.map((q, idx) => (
              <li key={idx}>{q}</li>
            ))}
          </ol>
        </section>
      </div>
    </div>
  );
}
