import { useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  useReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import { AlertOctagon, ExternalLink, Loader2, Lock, RefreshCw, Upload, X } from "lucide-react";
import {
  ROLE_LABELS,
  VERDICT_META,
  type ExtractedClaim,
  type GraphNodeData,
  type NodeStatus,
  type SourceRole,
  type TraceGraph,
  type Verdict,
} from "../lib/api";

interface ProvenanceGraphProps {
  graph: TraceGraph;
  selectedClaimId: string | null;
  claims?: ExtractedClaim[];
  onSelectClaim?: (claimId: string) => void;
  onUnlockPdf?: (claimId: string, file: File, paperId?: string | null) => Promise<void>;
}

interface CustomPaperNodeData extends GraphNodeData {
  isHighlighted: boolean;
  isDimmed: boolean;
}

type PaperFlowNode = Node<CustomPaperNodeData, "paperNode">;

function PaperGraphNode({ data }: NodeProps<PaperFlowNode>) {
  const status = (data.status ?? "RESOLVED") as NodeStatus;
  const role = (data.role ?? "UNKNOWN") as SourceRole;
  const verdict = data.verdict as Verdict | null | undefined;
  const isRetracted = Boolean(data.is_retracted || status === "RETRACTED");
  const isPaywall = status === "PAYWALL_BLOCKED";
  const isCircular = status === "CIRCULAR_CITATION";
  const hop = typeof data.hop === "number" ? data.hop : 0;

  let borderStyle = "border-[var(--border-hairline)]";
  if (isRetracted) {
    borderStyle = "border-[var(--crimson)]";
  } else if (isPaywall) {
    borderStyle = "border-[var(--border-strong)] border-dashed";
  } else if (isCircular) {
    borderStyle = "border-[var(--amber)]";
  } else if (data.isHighlighted) {
    borderStyle = "border-[var(--cobalt)] ring-2 ring-[var(--cobalt)]/20";
  } else if (verdict && VERDICT_META[verdict]) {
    borderStyle = VERDICT_META[verdict].borderClass;
  }

  return (
    <motion.div
      initial={{ opacity: 0, scale: 0.96 }}
      animate={{ opacity: data.isDimmed ? 0.72 : 1, scale: 1 }}
      transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
      className={`w-[252px] rounded-lg border bg-[var(--bg-card)] p-3.5 text-[var(--text-ink)] ${borderStyle}`}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="!h-2.5 !w-2.5 !border-[var(--bg-card)] !bg-[var(--cobalt)]"
      />

      <div className="flex items-center justify-between gap-2 font-mono text-[10px]">
        <span className="font-semibold text-[var(--text-ink)]">
          {hop === 0 ? "HOP 0 · ROOT" : `HOP ${hop}`}
        </span>
        <span className="truncate text-[var(--text-muted)]">
          {data.year ? `${data.year} · ` : ""}
          {ROLE_LABELS[role] ?? role}
        </span>
      </div>

      <p className="mt-2 line-clamp-2 text-[13px] font-semibold leading-snug tracking-[-0.015em] text-[var(--text-ink)]">
        {data.title || data.paper_id}
      </p>

      <div className="mt-2.5 flex flex-wrap items-center gap-x-2.5 gap-y-1 font-mono text-[10px]">
        {isRetracted && (
          <span className="inline-flex items-center gap-1 font-semibold text-[var(--crimson)]">
            <AlertOctagon className="h-2.5 w-2.5" />
            ✕ RETRACTED
          </span>
        )}

        {isPaywall && (
          <span className="inline-flex items-center gap-1 text-[var(--text-muted)]">
            <Lock className="h-2.5 w-2.5" />
            PAYWALL
          </span>
        )}

        {isCircular && (
          <span className="inline-flex items-center gap-1 font-semibold text-[var(--amber)]">
            <RefreshCw className="h-2.5 w-2.5" />
            ▲ CIRCULAR
          </span>
        )}

        {!isRetracted && verdict && VERDICT_META[verdict] && (
          <span
            className={`inline-flex items-center gap-1 font-semibold ${
              verdict === "SUPPORTED"
                ? "text-[var(--emerald)]"
                : verdict === "OVERGENERALIZED"
                  ? "text-[var(--amber)]"
                  : verdict === "UNVERIFIABLE"
                    ? "text-[var(--text-muted)]"
                    : "text-[var(--crimson)]"
            }`}
          >
            <span>
              {verdict === "SUPPORTED"
                ? "✓"
                : verdict === "OVERGENERALIZED"
                  ? "▲"
                  : verdict === "UNVERIFIABLE"
                    ? "—"
                    : "✕"}
            </span>
            <span>{VERDICT_META[verdict].shortLabel}</span>
          </span>
        )}
      </div>

      <Handle
        type="source"
        position={Position.Right}
        className="!h-2.5 !w-2.5 !border-[var(--bg-card)] !bg-[var(--text-muted)]"
      />
    </motion.div>
  );
}

function AutoFitController({ triggerKey }: { triggerKey: string }) {
  const { fitView } = useReactFlow();

  useEffect(() => {
    const raf = window.requestAnimationFrame(() => {
      void fitView({ padding: 0.25, duration: 240 });
    });
    return () => window.cancelAnimationFrame(raf);
  }, [fitView, triggerKey]);

  return null;
}

const NODE_TYPES = {
  paperNode: PaperGraphNode,
};

function edgeStrokeColor(relation: string | undefined): string {
  switch (relation) {
    case "supports":
      return "#047857";
    case "overgeneralized":
      return "#B45309";
    case "contradicts":
      return "#BE123C";
    case "retracted":
      return "#BE123C";
    case "circular":
      return "#B45309";
    case "paywall_blocked":
      return "#64748B";
    default:
      return "#0369A1";
  }
}

function resolveOriginalSourceUrl(data: GraphNodeData, nodeId: string): string | null {
  if (data.doi && data.doi.trim()) {
    const cleanDoi = data.doi
      .trim()
      .replace(/^https?:\/\/(dx\.)?doi\.org\//i, "")
      .replace(/^doi:/i, "");
    if (cleanDoi) return `https://doi.org/${cleanDoi}`;
  }

  const rawArxiv =
    data.arxiv_id ||
    (nodeId.toLowerCase().startsWith("arxiv:") ? nodeId.slice(6) : null) ||
    (data.paper_id?.toLowerCase().startsWith("arxiv:") ? data.paper_id.slice(6) : null);
  if (rawArxiv && rawArxiv.trim()) {
    return `https://arxiv.org/abs/${rawArxiv.trim()}`;
  }

  const rawOpenAlex =
    data.openalex_id ||
    (/^W\d+$/i.test(data.paper_id ?? "") ? data.paper_id : null) ||
    (/^W\d+$/i.test(nodeId) ? nodeId : null);
  if (rawOpenAlex && rawOpenAlex.trim()) {
    const cleaned = rawOpenAlex.trim().replace(/^https?:\/\/openalex\.org\//i, "");
    return `https://openalex.org/${cleaned}`;
  }

  if (data.pdf_url && /^https?:\/\//i.test(data.pdf_url)) {
    return data.pdf_url;
  }

  return null;
}

export function ProvenanceGraph({
  graph,
  selectedClaimId,
  claims = [],
  onSelectClaim,
  onUnlockPdf,
}: ProvenanceGraphProps) {
  const [inspectedNodeId, setInspectedNodeId] = useState<string | null>(null);
  const [isUnlockingNode, setIsUnlockingNode] = useState(false);
  const nodeFileInputRef = useRef<HTMLInputElement | null>(null);

  const { nodes, edges } = useMemo(() => {
    const activeNodeIds = new Set<string>();
    if (selectedClaimId) {
      for (const edge of graph.edges) {
        if (edge.data?.claim_id === selectedClaimId) {
          activeNodeIds.add(edge.source);
          activeNodeIds.add(edge.target);
        }
      }
      for (const node of graph.nodes) {
        if (node.data?.claim_ids?.includes(selectedClaimId)) {
          activeNodeIds.add(node.id);
        }
      }
    }

    const rfNodes: PaperFlowNode[] = graph.nodes.map((node, index) => {
      const hasFilter = Boolean(selectedClaimId && activeNodeIds.size > 0);
      const isHighlighted = hasFilter && activeNodeIds.has(node.id);
      const isDimmed = hasFilter && !isHighlighted;
      return {
        id: node.id,
        type: "paperNode",
        position: node.position ?? { x: (node.data.hop ?? 0) * 340, y: index * 165 },
        data: {
          ...node.data,
          isHighlighted,
          isDimmed,
        },
      };
    });

    const rfEdges: Edge[] = graph.edges.map((edge) => {
      const relation = edge.data?.relation;
      const belongsToClaim = !selectedClaimId || edge.data?.claim_id === selectedClaimId;
      const semanticStroke = edgeStrokeColor(relation);
      const stroke = belongsToClaim ? semanticStroke : "#9CA3AF";
      return {
        id: edge.id,
        source: edge.source,
        target: edge.target,
        label: edge.label ?? edge.data?.citation_label ?? "",
        animated: belongsToClaim && (edge.animated || Boolean(selectedClaimId)),
        style: {
          stroke,
          strokeWidth: belongsToClaim ? 2.1 : 1.4,
          opacity: belongsToClaim ? 1 : 0.7,
          strokeDasharray: relation === "paywall_blocked" ? "5 4" : undefined,
        },
        labelStyle: {
          fill: "var(--text-ink)",
          fontSize: 10,
          fontFamily: "IBM Plex Mono, monospace",
          fontWeight: 500,
        },
        labelBgStyle: {
          fill: "var(--bg-card)",
          fillOpacity: 0.96,
          stroke: "var(--border-hairline)",
          strokeWidth: 0.85,
        },
        labelBgPadding: [6, 3] as [number, number],
        labelBgBorderRadius: 4,
        markerEnd: {
          type: MarkerType.ArrowClosed,
          color: stroke,
        },
      };
    });

    return { nodes: rfNodes, edges: rfEdges };
  }, [graph, selectedClaimId]);

  const inspectedNode = useMemo(
    () => graph.nodes.find((n) => n.id === inspectedNodeId) ?? null,
    [graph.nodes, inspectedNodeId]
  );

  const inspectedUrl = useMemo(
    () => (inspectedNode ? resolveOriginalSourceUrl(inspectedNode.data, inspectedNode.id) : null),
    [inspectedNode]
  );

  const inspectedClaimIds = useMemo(() => {
    if (!inspectedNode) return [];
    const ids = new Set<string>();
    if (Array.isArray(inspectedNode.data.claim_ids)) {
      for (const cid of inspectedNode.data.claim_ids) {
        if (typeof cid === "string" && cid) ids.add(cid);
      }
    }
    for (const edge of graph.edges) {
      if (
        (edge.source === inspectedNode.id || edge.target === inspectedNode.id) &&
        edge.data?.claim_id
      ) {
        ids.add(edge.data.claim_id);
      }
    }
    return Array.from(ids);
  }, [inspectedNode, graph.edges]);

  const claimById = useMemo(
    () => new Map(claims.map((c) => [c.claim_id, c])),
    [claims]
  );

  if (graph.nodes.length === 0) {
    return (
      <div className="flex h-full min-h-[360px] w-full items-center justify-center bg-[var(--bg-paper)] text-xs text-[var(--text-muted)]">
        No provenance nodes recorded for this audit.
      </div>
    );
  }

  return (
    <div className="relative flex h-full min-h-[420px] w-full flex-col bg-[var(--bg-paper)]">
      <div className="relative min-h-0 flex-1 w-full">
        <div className="absolute inset-0">
          <ReactFlow
            nodes={nodes}
            edges={edges}
            nodeTypes={NODE_TYPES}
            fitView
            fitViewOptions={{ padding: 0.25 }}
            onNodeClick={(_evt, node) => setInspectedNodeId(node.id)}
            onPaneClick={() => setInspectedNodeId(null)}
            proOptions={{ hideAttribution: true }}
          >
            <AutoFitController
              triggerKey={`${graph.nodes.length}-${graph.edges.length}-${selectedClaimId ?? "all"}`}
            />
            <Background color="var(--border-hairline)" gap={22} size={1.2} />
            <Controls showInteractive={false} />
          </ReactFlow>
        </div>

        <AnimatePresence>
          {inspectedNode && (
            <motion.div
              key={inspectedNode.id}
              initial={{ opacity: 0, y: -6, scale: 0.98 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: -6, scale: 0.98 }}
              transition={{ duration: 0.16, ease: [0.22, 1, 0.36, 1] }}
              className="absolute right-3 top-3 z-20 w-[316px] max-w-[calc(100%-24px)] rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)] p-4 text-[var(--text-ink)]"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 font-mono text-[10px]">
                  <span className="rounded border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-1.5 py-0.5 font-semibold text-[var(--text-ink)]">
                    {typeof inspectedNode.data.hop === "number"
                      ? inspectedNode.data.hop === 0
                        ? "HOP 0 · ROOT"
                        : `HOP ${inspectedNode.data.hop}`
                      : "HOP 0"}
                  </span>
                  {inspectedNode.data.year && (
                    <span className="text-[var(--text-muted)]">{inspectedNode.data.year}</span>
                  )}
                </div>

                <button
                  type="button"
                  onClick={() => setInspectedNodeId(null)}
                  className="rounded p-1 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-subtle)] hover:text-[var(--text-ink)]"
                  title="Close"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>

              <h3 className="mt-2 font-serif text-[15px] font-semibold leading-snug tracking-[-0.015em] text-[var(--text-ink)]">
                {inspectedNode.data.title || inspectedNode.id}
              </h3>

              {Array.isArray(inspectedNode.data.authors) && inspectedNode.data.authors.length > 0 && (
                <p className="mt-1 text-xs text-[var(--text-muted)]">
                  {inspectedNode.data.authors.slice(0, 3).join(", ")}
                  {inspectedNode.data.authors.length > 3 ? " et al." : ""}
                </p>
              )}

              {inspectedNode.data.snippet && (
                <p className="mt-2.5 line-clamp-3 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-paper)] px-2.5 py-2 text-xs leading-relaxed text-[var(--text-ink)]">
                  &ldquo;{inspectedNode.data.snippet}&rdquo;
                </p>
              )}

              {inspectedClaimIds.length > 0 && onSelectClaim && (
                <div className="mt-3 space-y-1.5 border-t border-[var(--border-hairline)] pt-2.5">
                  <span className="block font-mono text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
                    Linked claims ({inspectedClaimIds.length})
                  </span>
                  <div className="flex flex-wrap gap-1.5">
                    {inspectedClaimIds.map((cid) => {
                      const linkedClaim = claimById.get(cid);
                      const isCurrent = cid === selectedClaimId;
                      return (
                        <button
                          key={cid}
                          type="button"
                          onClick={() => onSelectClaim(cid)}
                          title={linkedClaim?.text ?? cid}
                          className={`inline-flex max-w-full items-center gap-1.5 rounded border px-2 py-0.5 text-left text-[11px] transition-colors ${
                            isCurrent
                              ? "border-[var(--cobalt-border)] bg-[var(--cobalt-soft)] text-[var(--cobalt)]"
                              : "border-[var(--border-hairline)] bg-[var(--bg-subtle)] text-[var(--text-ink)] hover:border-[var(--cobalt)]"
                          }`}
                        >
                          <span className="shrink-0 font-mono text-[10px] text-[var(--text-muted)]">
                            {cid}
                          </span>
                          {linkedClaim && (
                            <span className="truncate">{linkedClaim.text}</span>
                          )}
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              <div className="mt-3.5 flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-hairline)] pt-3">
                <span className="truncate font-mono text-[10px] text-[var(--text-muted)]">
                  {inspectedNode.data.doi
                    ? inspectedNode.data.doi
                    : inspectedNode.data.arxiv_id
                      ? `arXiv:${inspectedNode.data.arxiv_id}`
                      : inspectedNode.id}
                </span>

                <div className="flex items-center gap-1.5">
                  {onUnlockPdf && inspectedNode.data.status === "PAYWALL_BLOCKED" && (
                    <>
                      <input
                        ref={nodeFileInputRef}
                        type="file"
                        accept=".pdf,application/pdf"
                        className="hidden"
                        onChange={async (e) => {
                          const file = e.target.files?.[0];
                          const targetClaim =
                            selectedClaimId ??
                            (Array.isArray(inspectedNode.data.claim_ids)
                              ? inspectedNode.data.claim_ids[0]
                              : null);
                          if (!file || !targetClaim) return;
                          setIsUnlockingNode(true);
                          try {
                            await onUnlockPdf(targetClaim, file, inspectedNode.id);
                          } finally {
                            setIsUnlockingNode(false);
                            if (nodeFileInputRef.current) nodeFileInputRef.current.value = "";
                          }
                        }}
                      />
                      <motion.button
                        type="button"
                        whileTap={{ scale: 0.97 }}
                        disabled={isUnlockingNode}
                        onClick={() => nodeFileInputRef.current?.click()}
                        className="inline-flex shrink-0 items-center gap-1 rounded border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-2 py-1 text-[11px] font-medium text-[var(--text-ink)] transition-colors hover:border-[var(--cobalt)] disabled:opacity-50"
                      >
                        {isUnlockingNode ? (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        ) : (
                          <Upload className="h-3 w-3" />
                        )}
                        Upload PDF
                      </motion.button>
                    </>
                  )}

                  {inspectedUrl ? (
                    <motion.a
                      whileTap={{ scale: 0.97 }}
                      href={inspectedUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-[var(--cobalt)] px-2.5 py-1 text-[11px] font-semibold text-white transition-colors hover:bg-[var(--cobalt-hover)]"
                    >
                      Open original source
                      <ExternalLink className="h-3 w-3" />
                    </motion.a>
                  ) : (
                    <span className="shrink-0 font-mono text-[10px] text-[var(--text-faint)]">
                      No external link
                    </span>
                  )}
                </div>
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </div>
  );
}
