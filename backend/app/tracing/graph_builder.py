"""React Flow (`@xyflow/react`) provenance DAG builder with hop-column auto-layout."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Optional

from app.domain.enums import NodeStatus, SourceRole, Verdict
from app.domain.schemas import GraphEdge, GraphNode, GraphPosition, PaperMetadata, TraceGraph

_HOP_X_SPACING = 360.0
_NODE_Y_SPACING = 180.0

_VERDICT_TO_RELATION: dict[Verdict, str] = {
    Verdict.SUPPORTED: "supports",
    Verdict.OVERGENERALIZED: "overgeneralized",
    Verdict.CONTRADICTED: "contradicts",
    Verdict.MISATTRIBUTED: "misattributed",
    Verdict.UNVERIFIABLE: "unverifiable",
    Verdict.RETRACTED: "retracted",
}


class GraphBuilder:
    """Builds a deduplicated TraceGraph with clean column coordinates (`x = hop * 360`)."""

    def __init__(self) -> None:
        self._nodes: dict[str, dict[str, Any]] = {}
        self._edges: dict[str, GraphEdge] = {}

    def add_node(
        self,
        paper: PaperMetadata,
        *,
        hop: int,
        status: NodeStatus,
        claim_id: Optional[str] = None,
        snippet: Optional[str] = None,
        verdict: Optional[Verdict] = None,
        role_override: Optional[SourceRole] = None,
    ) -> str:
        """Insert or merge a paper node into the provenance graph."""
        node_id = paper.paper_id
        role = role_override or paper.source_role

        if node_id not in self._nodes:
            self._nodes[node_id] = {
                "paper_id": paper.paper_id,
                "title": paper.title,
                "authors": list(paper.authors),
                "year": paper.year,
                "doi": paper.doi,
                "arxiv_id": paper.arxiv_id,
                "openalex_id": paper.openalex_id,
                "pdf_url": paper.pdf_url,
                "role": role.value,
                "status": status.value,
                "is_retracted": paper.is_retracted,
                "hop": hop,
                "claim_ids": [claim_id] if claim_id else [],
                "snippet": (snippet[:280] if snippet else None),
                "verdict": verdict.value if verdict else None,
            }
            return node_id

        existing = self._nodes[node_id]
        existing["hop"] = min(int(existing["hop"]), hop)
        if claim_id and claim_id not in existing["claim_ids"]:
            existing["claim_ids"].append(claim_id)
        if paper.is_retracted:
            existing["is_retracted"] = True
            existing["status"] = NodeStatus.RETRACTED.value
        elif existing["status"] == NodeStatus.NOT_FOUND.value and status != NodeStatus.NOT_FOUND:
            existing["status"] = status.value
        if role != SourceRole.UNKNOWN and existing["role"] == SourceRole.UNKNOWN.value:
            existing["role"] = role.value
        if snippet and not existing.get("snippet"):
            existing["snippet"] = snippet[:280]
        if verdict is not None:
            existing["verdict"] = verdict.value
        return node_id

    def update_node_verdict(self, paper_id: str, verdict: Verdict) -> None:
        """Annotate a node with the final verification verdict."""
        if paper_id in self._nodes:
            self._nodes[paper_id]["verdict"] = verdict.value

    def add_edge(
        self,
        source: str,
        target: str,
        *,
        claim_id: str,
        citation_label: str,
        relation: str = "cites",
        label: Optional[str] = None,
        animated: bool = False,
    ) -> str:
        """Insert or update a directed provenance edge compatible with `@xyflow/react`."""
        edge_id = f"{source}__{target}__{claim_id}"
        display_label = label or citation_label or relation
        self._edges[edge_id] = GraphEdge(
            id=edge_id,
            source=source,
            target=target,
            label=display_label,
            animated=animated,
            data={
                "claim_id": claim_id,
                "citation_label": citation_label,
                "relation": relation,
            },
        )
        return edge_id

    def apply_verdict_to_claim_edges(self, claim_id: str, verdict: Verdict) -> None:
        """Update terminal edges of a claim to reflect the final verification outcome."""
        relation = _VERDICT_TO_RELATION.get(verdict, "cites")
        for edge in self._edges.values():
            if edge.data.get("claim_id") != claim_id:
                continue
            current_rel = edge.data.get("relation")
            if current_rel in {"retracted", "paywall_blocked", "circular"}:
                continue
            edge.data["relation"] = relation
            if verdict in {Verdict.CONTRADICTED, Verdict.RETRACTED, Verdict.OVERGENERALIZED}:
                edge.animated = True

    def build(self) -> TraceGraph:
        """Compute non-overlapping column positions (`x = hop * 360`) and return TraceGraph."""
        columns: dict[int, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
        for node_id, data in self._nodes.items():
            columns[int(data.get("hop", 0))].append((node_id, data))

        graph_nodes: list[GraphNode] = []
        for hop in sorted(columns.keys()):
            col_nodes = columns[hop]
            col_nodes.sort(key=lambda item: (item[1].get("title") or "", item[0]))
            total = len(col_nodes)
            y_offset = -((total - 1) * _NODE_Y_SPACING) / 2.0

            for idx, (node_id, data) in enumerate(col_nodes):
                graph_nodes.append(
                    GraphNode(
                        id=node_id,
                        type="paperNode",
                        data=dict(data),
                        position=GraphPosition(
                            x=round(hop * _HOP_X_SPACING, 1),
                            y=round(y_offset + idx * _NODE_Y_SPACING, 1),
                        ),
                    )
                )

        return TraceGraph(nodes=graph_nodes, edges=list(self._edges.values()))
