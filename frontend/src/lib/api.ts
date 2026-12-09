import { useEffect, useRef, useState } from "react";

export type Verdict =
  | "SUPPORTED"
  | "OVERGENERALIZED"
  | "CONTRADICTED"
  | "MISATTRIBUTED"
  | "UNVERIFIABLE"
  | "RETRACTED";

export type ClaimType = "OWN_FINDING" | "CITED_CLAIM" | "METHODOLOGY_CONTEXT";

export type SourceRole =
  | "PRIMARY_EMPIRICAL"
  | "SECONDARY_REVIEW"
  | "BRIDGE_CITATION"
  | "PREPRINT"
  | "UNKNOWN";

export type NodeStatus =
  | "RESOLVED"
  | "PAYWALL_BLOCKED"
  | "CIRCULAR_CITATION"
  | "MAX_DEPTH_REACHED"
  | "NOT_FOUND"
  | "RETRACTED";

export type ReviewStatus =
  | "PENDING"
  | "PARSING"
  | "EXTRACTING"
  | "TRACING"
  | "VERIFYING"
  | "COMPLETED"
  | "FAILED";

export type DriftSeverity =
  | "NONE"
  | "MINOR_EXAGGERATION"
  | "MAJOR_DISTORTION"
  | "REVERSAL";

export interface BoundingBox {
  page: number;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
  page_width: number;
  page_height: number;
}

export interface TextSpan {
  quote: string;
  section: string | null;
  bbox: BoundingBox | null;
}

export interface QuantitativeMetrics {
  sample_size: string | null;
  p_value: string | null;
  effect_size: string | null;
  confidence_interval: string | null;
  population_or_dataset: string | null;
}

export interface PaperMetadata {
  paper_id: string;
  title: string;
  authors: string[];
  year: number | null;
  doi: string | null;
  arxiv_id: string | null;
  openalex_id: string | null;
  venue: string | null;
  pdf_url: string | null;
  abstract: string | null;
  is_retracted: boolean;
  source_role: SourceRole;
}

export interface ExtractedClaim {
  claim_id: string;
  text: string;
  claim_type: ClaimType;
  source_span: TextSpan;
  cited_ref_labels: string[];
  metrics: QuantitativeMetrics | null;
}

export interface DriftStep {
  hop: number;
  paper_id: string;
  paper_title: string;
  year: number | null;
  statement_in_paper: string;
  hedge_level: string;
  distortion_note: string;
}

export interface EvidenceVerdict {
  claim_id: string;
  reasoning_steps?: string[];
  verdict: Verdict;
  confidence: number;
  drift_severity: DriftSeverity;
  summary: string;
  methodology_strength: string;
  source_quote: string | null;
  primary_paper_id: string | null;
  primary_section?: string | null;
  primary_page?: number | null;
  drift_timeline: DriftStep[];
  warnings: string[];
}

export interface GraphPosition {
  x: number;
  y: number;
}

export interface GraphNodeData extends Record<string, unknown> {
  paper_id?: string;
  title?: string;
  authors?: string[];
  year?: number | null;
  doi?: string | null;
  arxiv_id?: string | null;
  openalex_id?: string | null;
  pdf_url?: string | null;
  role?: SourceRole;
  status?: NodeStatus;
  is_retracted?: boolean;
  hop?: number;
  claim_ids?: string[];
  snippet?: string | null;
  verdict?: Verdict | null;
}

export interface GraphNode {
  id: string;
  type: string;
  data: GraphNodeData;
  position: GraphPosition | null;
}

export interface GraphEdgeData extends Record<string, unknown> {
  claim_id?: string;
  citation_label?: string;
  relation?: string;
}

export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  label: string | null;
  animated: boolean;
  data: GraphEdgeData;
}

export interface TraceGraph {
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface TraceEvent {
  review_id: string;
  stage: ReviewStatus;
  message: string;
  progress: number;
  payload: Record<string, unknown>;
  timestamp: string;
}

export type RubricVerdict =
  | "Verified"
  | "Contradicted"
  | "Cannot be assessed"
  | "Supported"
  | "Partially supported"
  | "Not supported";

export type RecommendationDecision =
  | "Accept"
  | "Minor revision"
  | "Major revision"
  | "Reject";

export type ConfidenceLevel = "High" | "Medium" | "Low";

export interface SupplementArtifact {
  filename: string;
  file_type: string;
  line_count: number;
  summary: string;
  preview_lines: string[];
}

export interface EvidenceLocationCitation {
  paper_id: string;
  section: string | null;
  page: number | null;
  figure: string | null;
  table: string | null;
  file_line: string | null;
  quote: string | null;
}

export interface DossierEvidenceCheck {
  claim_number: number;
  claim_id: string;
  claim_text: string;
  verdict: RubricVerdict;
  audit_verdict?: Verdict | null;
  rationale: string;
  citations: EvidenceLocationCitation[];
}

export interface DataCodeCheckItem {
  item: string;
  location: string | null;
  details: string;
}

export interface DataAndCodeCheck {
  verified: DataCodeCheckItem[];
  failed: DataCodeCheckItem[];
  could_not_be_run: DataCodeCheckItem[];
  summary: string;
}

export interface ReportingGaps {
  documented_problems: string[];
  missing_information: string[];
}

export interface EditorialRecommendation {
  decision: RecommendationDecision;
  confidence_level: ConfidenceLevel;
  confidence_percent: number;
  justification: string;
}

export interface ReviewDossier {
  summary: string;
  main_claims: string[];
  evidence_check: DossierEvidenceCheck[];
  data_and_code_check: DataAndCodeCheck;
  reporting_gaps: ReportingGaps;
  questions_for_authors: string[];
  recommendation: EditorialRecommendation;
  language: string;
}

export interface CollectionCriticalFinding {
  paper_id: string;
  review_id: string;
  paper_title: string;
  claim_id: string;
  verdict: RubricVerdict;
  summary: string;
  location: string;
}

export interface CollectionSummary {
  total_papers: number;
  review_ids: string[];
  recommendation_distribution: Record<string, number>;
  verdict_distribution: Record<string, number>;
  recurring_patterns: string[];
  critical_findings: CollectionCriticalFinding[];
  executive_summary: string;
  markdown: string;
  language: string;
  generated_at: string;
}

export type ForensicAlertType =
  | "hidden_text"
  | "prompt_injection"
  | "suspicious_metadata"
  | "duplicate_image"
  | "dangerous_code"
  | "processing_error";

export type ForensicSeverity = "low" | "medium" | "high";

export interface ForensicAlert {
  type: ForensicAlertType;
  severity: ForensicSeverity;
  detail: string;
  location: string | null;
}

export interface ForensicAudit {
  sha256: string;
  supplementary_hashes: Record<string, string>;
  alerts: ForensicAlert[];
  clean: boolean;
  summary: string;
}

export type StatisticalAlertType =
  | "pvalue_mismatch"
  | "grim_violation"
  | "impossible_percentage"
  | "ratio_mismatch"
  | "processing_error";

export interface StatisticalAlert {
  type: StatisticalAlertType;
  severity: ForensicSeverity;
  detail: string;
  location: string | null;
  reported_value: string | null;
  computed_value: string | null;
}

export interface StatisticalAudit {
  alerts: StatisticalAlert[];
  checked_count: number;
  clean: boolean;
  summary: string;
}

export interface ColumnProfile {
  name: string;
  inferred_type: string;
  non_null_count: number;
  missing_count: number;
  mean: number | null;
  std: number | null;
  min_val: number | null;
  max_val: number | null;
  top_values: Record<string, number>;
}

export interface DatasetProfile {
  filename: string;
  row_count: number;
  column_count: number;
  columns: ColumnProfile[];
  truncated: boolean;
  summary: string;
  error: string | null;
}

export type GroundingIssueType =
  | "page_autocorrected"
  | "page_out_of_range"
  | "quote_not_found"
  | "file_not_found"
  | "line_out_of_range";

export interface GroundingIssue {
  type: GroundingIssueType;
  severity: ForensicSeverity;
  target: string;
  detail: string;
  original_location: string | null;
  corrected_location: string | null;
}

export interface GroundingAudit {
  checked_references: number;
  verified_count: number;
  autocorrected_count: number;
  unverified_count: number;
  issues: GroundingIssue[];
  clean: boolean;
}

export interface RetractionRecord {
  doi: string;
  status: "retracted" | "expression_of_concern" | "clean" | "unknown";
  source: "openalex" | "crossref" | "none";
  title: string | null;
  retraction_date: string | null;
  detail: string | null;
}

export interface RetractionAudit {
  checked_dois: number;
  retracted_count: number;
  concern_count: number;
  records: RetractionRecord[];
  clean: boolean;
  summary: string;
  error: string | null;
}

export interface BatchFileProgress {
  filename: string;
  status: "pending" | "running" | "completed" | "failed";
  review_id: string | null;
  error: string | null;
}

export interface BatchStatusResponse {
  batch_id: string;
  status: "pending" | "running" | "completed" | "failed";
  language: string;
  total_files: number;
  completed_files: number;
  failed_files: number;
  files: BatchFileProgress[];
  collection_summary: CollectionSummary | null;
  created_at: string;
}

export type TableTextAlertType =
  | "value_mismatch"
  | "percentage_mismatch"
  | "sample_size_mismatch"
  | "missing_in_table"
  | "direction_mismatch"
  | "processing_error";

export interface TableTextAlert {
  type: TableTextAlertType;
  severity: ForensicSeverity;
  detail: string;
  text_location: string | null;
  table_location: string | null;
  reported_in_text: string | null;
  found_in_table: string | null;
}

export interface TableTextAudit {
  alerts: TableTextAlert[];
  checked_claims: number;
  clean: boolean;
  summary: string;
}

export type EffectSizeType =
  | "cohens_d"
  | "hedges_g"
  | "odds_ratio"
  | "risk_ratio"
  | "eta_squared"
  | "other";

export type EffectSizeInterpretation =
  | "trivial"
  | "small"
  | "medium"
  | "large"
  | "very_large"
  | "unknown";

export interface EffectSizeResult {
  claim_or_location: string;
  effect_type: EffectSizeType;
  value: number | null;
  interpretation: EffectSizeInterpretation;
  significant_but_trivial: boolean;
  detail: string;
  severity: ForensicSeverity;
}

export interface EffectSizeAudit {
  results: EffectSizeResult[];
  clean: boolean;
  summary: string;
}

export interface TokenUsageSummary {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  llm_calls: number;
  estimated_cost_usd: number | null;
  models_used: string[];
  elapsed_seconds: number | null;
}

export interface CodeAuditFinding {
  severity: ForensicSeverity;
  category: string;
  location: string;
  detail: string;
}

export interface ScriptExecutionResult {
  filename: string;
  language: string;
  status: "executed" | "failed" | "blocked" | "skipped";
  returncode: number | null;
  elapsed_seconds: number;
  stdout: string;
  stderr: string;
  created_files: string[];
  reason: string | null;
}

export interface ReanalysisAudit {
  executions: ScriptExecutionResult[];
  code_findings: CodeAuditFinding[];
  indexed_files: string[];
  code_context: string;
  summary: string;
}

export interface ReviewResult {
  review_id: string;
  status: ReviewStatus;
  root_paper: PaperMetadata | null;
  claims: ExtractedClaim[];
  verdicts: EvidenceVerdict[];
  graph: TraceGraph;
  overall_fidelity_score: number | null;
  dossier?: ReviewDossier | null;
  forensic_audit?: ForensicAudit | null;
  statistical_audit?: StatisticalAudit | null;
  dataset_profiles?: DatasetProfile[];
  reanalysis_audit?: ReanalysisAudit | null;
  grounding_audit?: GroundingAudit | null;
  retraction_audit?: RetractionAudit | null;
  table_text_audit?: TableTextAudit | null;
  effect_size_audit?: EffectSizeAudit | null;
  supplements?: SupplementArtifact[];
  usage?: TokenUsageSummary | null;
  language?: string;
  created_at: string;
  error: string | null;
}

export interface ReviewSummary {
  review_id: string;
  status: ReviewStatus;
  title: string | null;
  overall_fidelity_score: number | null;
  claims_count: number;
  pdf_path: string | null;
  created_at: string;
  updated_at: string;
  error: string | null;
}

export interface CreateReviewResponse {
  review_id: string;
  status: ReviewStatus;
}

export interface VerdictVisualMeta {
  label: string;
  shortLabel: string;
  badgeClass: string;
  lightBadgeClass: string;
  borderClass: string;
  dotClass: string;
  accentHex: string;
}

export const VERDICT_META: Record<Verdict, VerdictVisualMeta> = {
  SUPPORTED: {
    label: "Supported",
    shortLabel: "SUPPORTED",
    badgeClass:
      "bg-[var(--emerald-soft)] text-[var(--emerald)] border-[var(--emerald-border)]",
    lightBadgeClass:
      "bg-[var(--emerald-soft)] text-[var(--emerald)] border-[var(--emerald-border)]",
    borderClass: "border-[var(--emerald-border)]",
    dotClass: "bg-[var(--emerald)]",
    accentHex: "#047857",
  },
  OVERGENERALIZED: {
    label: "Overgeneralized",
    shortLabel: "OVERGENERALIZED",
    badgeClass:
      "bg-[var(--amber-soft)] text-[var(--amber)] border-[var(--amber-border)]",
    lightBadgeClass:
      "bg-[var(--amber-soft)] text-[var(--amber)] border-[var(--amber-border)]",
    borderClass: "border-[var(--amber-border)]",
    dotClass: "bg-[var(--amber)]",
    accentHex: "#B45309",
  },
  CONTRADICTED: {
    label: "Contradicted",
    shortLabel: "CONTRADICTED",
    badgeClass:
      "bg-[var(--crimson-soft)] text-[var(--crimson)] border-[var(--crimson-border)]",
    lightBadgeClass:
      "bg-[var(--crimson-soft)] text-[var(--crimson)] border-[var(--crimson-border)]",
    borderClass: "border-[var(--crimson-border)]",
    dotClass: "bg-[var(--crimson)]",
    accentHex: "#B91C1C",
  },
  RETRACTED: {
    label: "Retracted",
    shortLabel: "RETRACTED",
    badgeClass:
      "bg-[var(--crimson-soft)] text-[var(--crimson)] border-[var(--crimson-border)] font-semibold",
    lightBadgeClass:
      "bg-[var(--crimson-soft)] text-[var(--crimson)] border-[var(--crimson-border)] font-semibold",
    borderClass: "border-[var(--crimson-border)]",
    dotClass: "bg-[var(--crimson)]",
    accentHex: "#B91C1C",
  },
  MISATTRIBUTED: {
    label: "Misattributed",
    shortLabel: "MISATTRIBUTED",
    badgeClass:
      "bg-[var(--crimson-soft)] text-[var(--crimson)] border-[var(--crimson-border)]",
    lightBadgeClass:
      "bg-[var(--crimson-soft)] text-[var(--crimson)] border-[var(--crimson-border)]",
    borderClass: "border-[var(--crimson-border)]",
    dotClass: "bg-[var(--crimson)]",
    accentHex: "#B91C1C",
  },
  UNVERIFIABLE: {
    label: "Unverifiable",
    shortLabel: "UNVERIFIABLE",
    badgeClass:
      "bg-[var(--bg-subtle)] text-[var(--text-muted)] border-[var(--border-hairline)]",
    lightBadgeClass:
      "bg-[var(--bg-subtle)] text-[var(--text-muted)] border-[var(--border-hairline)]",
    borderClass: "border-[var(--border-hairline)]",
    dotClass: "bg-[var(--text-faint)]",
    accentHex: "#525866",
  },
};

export const ROLE_LABELS: Record<SourceRole, string> = {
  PRIMARY_EMPIRICAL: "Primary Evidence",
  SECONDARY_REVIEW: "Secondary Review",
  BRIDGE_CITATION: "Bridge Citation",
  PREPRINT: "Preprint",
  UNKNOWN: "Unclassified",
};

const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "");

async function parseErrorMessage(response: Response): Promise<string> {
  try {
    const data = (await response.json()) as { detail?: string };
    if (data?.detail) return data.detail;
  } catch {
    // Ignore non-JSON error bodies
  }
  return `HTTP Error ${response.status}: ${response.statusText || "Request failed"}`;
}

export async function createReviewFromPdf(
  file: File,
  options?: { supplements?: File[]; language?: string }
): Promise<CreateReviewResponse> {
  const formData = new FormData();
  formData.append("file", file);
  if (options?.language) formData.append("language", options.language);
  for (const sup of options?.supplements ?? []) {
    formData.append("supplements", sup);
  }

  const response = await fetch(`${API_BASE}/api/reviews`, {
    method: "POST",
    body: formData,
  });

  if (!response.ok) {
    throw new Error(await parseErrorMessage(response));
  }
  return (await response.json()) as CreateReviewResponse;
}

export async function createReviewFromIdentifier(input: {
  doi?: string;
  arxiv_id?: string;
  supplements?: File[];
  language?: string;
}): Promise<CreateReviewResponse> {
  const formData = new FormData();
  if (input.doi?.trim()) formData.append("doi", input.doi.trim());
  if (input.arxiv_id?.trim()) formData.append("arxiv_id", input.arxiv_id.trim());
  if (input.language) formData.append("language", input.language);
  for (const sup of input.supplements ?? []) {
    formData.append("supplements", sup);
  }

  const response = await fetch(`${API_BASE}/api/reviews`, {
    method: "POST",
    body: formData,
  });

  if (!response.ok) {
    throw new Error(await parseErrorMessage(response));
  }
  return (await response.json()) as CreateReviewResponse;
}

export async function fetchCollectionSummary(options?: {
  review_ids?: string[];
  language?: string;
}): Promise<CollectionSummary> {
  const response = await fetch(`${API_BASE}/api/reviews/collection-summary`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      review_ids: options?.review_ids ?? null,
      language: options?.language ?? "en",
    }),
  });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response));
  }
  return (await response.json()) as CollectionSummary;
}

export async function createBatchReview(
  files: File[],
  language: string = "en"
): Promise<BatchStatusResponse> {
  const formData = new FormData();
  for (const f of files) {
    formData.append("files", f);
  }
  formData.append("language", language);

  const response = await fetch(`${API_BASE}/api/reviews/batch`, {
    method: "POST",
    body: formData,
  });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response));
  }
  return (await response.json()) as BatchStatusResponse;
}

export async function getBatchStatus(batchId: string): Promise<BatchStatusResponse> {
  const response = await fetch(`${API_BASE}/api/batches/${encodeURIComponent(batchId)}`);
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response));
  }
  return (await response.json()) as BatchStatusResponse;
}

export async function downloadCollectionZip(options?: {
  review_ids?: string[];
  language?: string;
}): Promise<void> {
  const response = await fetch(`${API_BASE}/api/reviews/export-zip`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      review_ids: options?.review_ids ?? null,
      language: options?.language ?? "en",
    }),
  });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response));
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "scitrace_collection_bundle.zip";
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export async function listReviews(): Promise<ReviewSummary[]> {
  const response = await fetch(`${API_BASE}/api/reviews`);
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response));
  }
  return (await response.json()) as ReviewSummary[];
}

export async function getReview(reviewId: string): Promise<ReviewResult> {
  const response = await fetch(`${API_BASE}/api/reviews/${encodeURIComponent(reviewId)}`);
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response));
  }
  return (await response.json()) as ReviewResult;
}

export async function deleteReview(reviewId: string): Promise<void> {
  const response = await fetch(`${API_BASE}/api/reviews/${encodeURIComponent(reviewId)}`, {
    method: "DELETE",
  });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response));
  }
}

export function getPdfUrl(reviewId: string): string {
  return `${API_BASE}/api/reviews/${encodeURIComponent(reviewId)}/pdf`;
}

export function getExportUrl(reviewId: string, format: "md" | "json"): string {
  return `${API_BASE}/api/reviews/${encodeURIComponent(reviewId)}/export?format=${format}`;
}

export async function unlockClaimWithPdf(
  reviewId: string,
  claimId: string,
  file: File,
  paperId?: string | null
): Promise<ReviewResult> {
  const formData = new FormData();
  formData.append("file", file);
  if (paperId) {
    formData.append("paper_id", paperId);
  }

  const response = await fetch(
    `${API_BASE}/api/reviews/${encodeURIComponent(reviewId)}/claims/${encodeURIComponent(claimId)}/unlock-pdf`,
    {
      method: "POST",
      body: formData,
    }
  );
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response));
  }
  return (await response.json()) as ReviewResult;
}

export interface TraceStreamState {
  events: TraceEvent[];
  latestEvent: TraceEvent | null;
  stage: ReviewStatus;
  progress: number;
  isConnected: boolean;
  error: string | null;
}

const STAGE_FALLBACK_PROGRESS: Record<ReviewStatus, number> = {
  PENDING: 8,
  PARSING: 22,
  EXTRACTING: 42,
  TRACING: 66,
  VERIFYING: 86,
  COMPLETED: 100,
  FAILED: 100,
};

export function useTraceStream(
  reviewId: string | null,
  onComplete?: (terminalEvent: TraceEvent) => void
): TraceStreamState {
  const [events, setEvents] = useState<TraceEvent[]>([]);
  const [latestEvent, setLatestEvent] = useState<TraceEvent | null>(null);
  const [stage, setStage] = useState<ReviewStatus>("PENDING");
  const [progress, setProgress] = useState<number>(0);
  const [isConnected, setIsConnected] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const onCompleteRef = useRef(onComplete);
  onCompleteRef.current = onComplete;

  useEffect(() => {
    if (!reviewId) {
      setEvents([]);
      setLatestEvent(null);
      setStage("PENDING");
      setProgress(0);
      setIsConnected(false);
      setError(null);
      return;
    }

    setEvents([]);
    setLatestEvent(null);
    setStage("PENDING");
    setProgress(5);
    setError(null);

    const streamUrl = `${API_BASE}/api/reviews/${encodeURIComponent(reviewId)}/stream`;
    let source: EventSource | null = null;
    let finished = false;
    let pollInFlight = false;
    let pollTimer: number | null = null;

    const finishWithTerminal = (terminal: TraceEvent) => {
      if (finished) return;
      finished = true;
      if (pollTimer !== null) {
        window.clearInterval(pollTimer);
        pollTimer = null;
      }
      if (source) {
        source.close();
        source = null;
      }
      setIsConnected(false);
      setStage(terminal.stage);
      setProgress(terminal.stage === "COMPLETED" ? 100 : terminal.progress);
      setLatestEvent(terminal);
      if (terminal.stage === "FAILED") {
        setError(terminal.message || "The audit failed on the server.");
      } else {
        setError(null);
      }
      onCompleteRef.current?.(terminal);
    };

    const pollStatusOnce = async () => {
      if (finished || pollInFlight) return;
      pollInFlight = true;
      try {
        const snapshot = await getReview(reviewId);
        if (finished) return;

        if (snapshot.status === "COMPLETED" || snapshot.status === "FAILED") {
          finishWithTerminal({
            review_id: reviewId,
            stage: snapshot.status,
            message:
              snapshot.status === "FAILED"
                ? snapshot.error ?? "The audit failed during processing."
                : "Audit completed.",
            progress: 100,
            payload: {},
            timestamp: new Date().toISOString(),
          });
          return;
        }

        setStage((prev) => (prev === snapshot.status ? prev : snapshot.status));
        setProgress((prev) =>
          Math.max(prev, STAGE_FALLBACK_PROGRESS[snapshot.status] ?? prev)
        );
        setError(null);
      } catch (err) {
        if (finished) return;
        const msg =
          err instanceof Error
            ? err.message
            : "Could not check audit status on the server.";
        setError(`Server connection error: ${msg}`);
      } finally {
        pollInFlight = false;
      }
    };

    const handlePayload = (rawData: string) => {
      if (finished) return;
      try {
        const parsed = JSON.parse(rawData) as TraceEvent;
        if (!parsed || !parsed.stage) return;
        setError(null);
        setEvents((prev) => [...prev, parsed]);
        setLatestEvent(parsed);
        setStage(parsed.stage);
        if (typeof parsed.progress === "number" && Number.isFinite(parsed.progress)) {
          setProgress(parsed.progress);
        }

        if (parsed.stage === "COMPLETED" || parsed.stage === "FAILED") {
          finishWithTerminal(parsed);
        }
      } catch {
        // Ignore malformed keepalive chunks
      }
    };

    try {
      source = new EventSource(streamUrl);
      source.onopen = () => {
        if (finished) return;
        setIsConnected(true);
        setError(null);
      };

      source.addEventListener("trace", (evt) => {
        handlePayload((evt as MessageEvent<string>).data);
      });

      source.onmessage = (evt) => {
        handlePayload(evt.data);
      };

      source.onerror = () => {
        if (finished) return;
        setIsConnected(false);
        if (source) {
          source.close();
          source = null;
        }
        void pollStatusOnce();
      };
    } catch {
      void pollStatusOnce();
    }

    pollTimer = window.setInterval(() => {
      void pollStatusOnce();
    }, 2500);

    return () => {
      finished = true;
      if (pollTimer !== null) {
        window.clearInterval(pollTimer);
        pollTimer = null;
      }
      if (source) {
        source.close();
        source = null;
      }
      setIsConnected(false);
    };
  }, [reviewId]);

  return {
    events,
    latestEvent,
    stage,
    progress,
    isConnected,
    error,
  };
}
