/** Visual tokens for Mesh KG explorer canvas — parity with static/kg/graph/theme.js */

import type { GraphEdgeDTO, GraphNodeDTO, GraphPayload, GraphSummary } from "./types";

export const KIND_SHAPE: Record<string, string> = {
  company: "round-rectangle",
  person: "ellipse",
  team: "hexagon",
  product: "round-rectangle",
  project: "diamond",
  issue: "round-rectangle",
  tech: "ellipse",
  capital: "ellipse",
  event: "round-rectangle",
  auto: "ellipse",
  other: "ellipse",
  unknown: "ellipse",
};

export const KIND_COLOR: Record<string, string> = {
  company: "#2F6B56",
  person: "#5D9277",
  team: "#6B8F71",
  product: "#8FAE7E",
  project: "#A3B18A",
  issue: "#78827C",
  tech: "#52B788",
  capital: "#95D5B2",
  event: "#78827C",
  auto: "#9AA59C",
  other: "#9AA59C",
  unknown: "#B0B8B2",
};

export const REL_COLOR: Record<string, string> = {
  cross_team_sync: "rgba(126, 176, 148, 0.72)",
  cross_team_gap: "rgba(196, 163, 90, 0.75)",
  member_of: "rgba(107, 143, 113, 0.7)",
  mentioned_in: "rgba(143, 163, 168, 0.7)",
  works_with: "rgba(93, 146, 119, 0.72)",
  external_weak: "rgba(184, 149, 106, 0.7)",
};

export const REL_COLOR_FALLBACK = "rgba(180, 210, 190, 0.4)";

export function kindShape(kind: string): string {
  return KIND_SHAPE[kind] || KIND_SHAPE.auto;
}

export function kindColor(kind: string, fallback?: string): string {
  return KIND_COLOR[kind] || fallback || KIND_COLOR.auto;
}

export function relColor(type?: string, weak?: boolean): string {
  if (weak) return REL_COLOR.external_weak;
  return (type && REL_COLOR[type]) || REL_COLOR_FALLBACK;
}

export function summarizeGraph(payload: GraphPayload | null | undefined): GraphSummary {
  const nodes = payload?.nodes || [];
  const edges = payload?.edges || [];
  const kinds: Record<string, number> = {};
  const rels: Record<string, number> = {};
  for (const n of nodes) {
    const k = n.kind || "auto";
    kinds[k] = (kinds[k] || 0) + 1;
  }
  for (const e of edges) {
    const t = e.type_label || e.type || "关系";
    rels[t] = (rels[t] || 0) + 1;
  }
  const kindDist = Object.entries(kinds)
    .map(([id, value]) => ({ id, value, color: kindColor(id) }))
    .sort((a, b) => b.value - a.value);
  const relDist = Object.entries(rels)
    .map(([id, value]) => ({ id, value }))
    .sort((a, b) => b.value - a.value);
  return {
    nodeCount: nodes.length,
    edgeCount: edges.length,
    liveNodes:
      payload?.meta?.live_nodes ?? nodes.filter((n) => n.source === "live").length,
    derivedNodes:
      payload?.meta?.derived_nodes ?? nodes.filter((n) => n.source === "derived").length,
    kindDist,
    relDist,
    dataNote: payload?.meta?.data_note || "",
    generatedAt: payload?.meta?.generated_at || "",
  };
}

export function toElements(payload: GraphPayload | null | undefined) {
  const elements: Array<Record<string, unknown>> = [];
  for (const n of (payload?.nodes || []) as GraphNodeDTO[]) {
    const kind = n.kind || "auto";
    const color = n.color || kindColor(kind);
    elements.push({
      group: "nodes",
      data: {
        id: n.id,
        label: n.name,
        kind,
        color,
        shape: kindShape(kind),
        size: n.size || 28,
        degree: n.degree || 0,
        meta: n,
      },
      position: n.position || undefined,
    });
  }
  for (const e of (payload?.edges || []) as GraphEdgeDTO[]) {
    const lineColor = relColor(e.type, e.weak);
    elements.push({
      group: "edges",
      data: {
        id: e.id,
        source: e.source,
        target: e.target,
        label: e.label || e.type_label || e.type || "",
        type: e.type || "",
        weak: !!e.weak,
        confidence: e.confidence || 0,
        lineColor,
        meta: e,
      },
    });
  }
  return elements;
}

export function baseStyles() {
  return [
    {
      selector: "node",
      style: {
        "background-color": "data(color)",
        shape: "data(shape)",
        label: "data(label)",
        color: "#EAF2EC",
        "font-size": 11,
        "font-weight": 500,
        "font-family": "Switzer, Noto Sans SC, sans-serif",
        "text-valign": "bottom",
        "text-margin-y": 8,
        "text-max-width": 92,
        "text-wrap": "ellipsis",
        "text-outline-width": 3,
        "text-outline-color": "rgba(15, 23, 20, 0.92)",
        width: "data(size)",
        height: "data(size)",
        "border-width": 1.5,
        "border-color": "rgba(255,255,255,0.2)",
        "overlay-opacity": 0,
        "transition-property":
          "opacity, width, height, border-width, border-color, background-color",
        "transition-duration": "150ms",
      },
    },
    {
      selector: "node.hover",
      style: {
        "border-width": 2.5,
        "border-color": "rgba(230, 242, 210, 0.88)",
        width: (ele: { data: (k: string) => unknown }) =>
          Math.min(54, (Number(ele.data("size")) || 28) * 1.14),
        height: (ele: { data: (k: string) => unknown }) =>
          Math.min(54, (Number(ele.data("size")) || 28) * 1.14),
        "z-index": 20,
      },
    },
    {
      selector: "edge",
      style: {
        width: 1.25,
        "line-color": "data(lineColor)",
        "target-arrow-color": "data(lineColor)",
        "target-arrow-shape": "triangle",
        "curve-style": "bezier",
        "control-point-step-size": 48,
        "arrow-scale": 0.7,
        label: "data(label)",
        "font-size": 8,
        color: "rgba(220,230,224,0.45)",
        "text-rotation": "autorotate",
        "text-margin-y": -8,
        "text-outline-width": 2,
        "text-outline-color": "rgba(15,23,20,0.85)",
        "text-opacity": 0,
        opacity: 0.9,
        "transition-property": "opacity, width, line-color, text-opacity",
        "transition-duration": "150ms",
      },
    },
    {
      selector: "edge[weak]",
      style: {
        "line-style": "dashed",
        "line-dash-pattern": [6, 4],
      },
    },
    {
      selector: "edge.hover, edge.highlight",
      style: {
        width: 2.4,
        "text-opacity": 1,
        color: "#E4EFE6",
        opacity: 1,
        "z-index": 15,
      },
    },
    {
      selector: ".faded",
      style: { opacity: 0.12 },
    },
    {
      selector: "node.highlight",
      style: {
        "border-width": 3,
        "border-color": "#D5E8B8",
        "z-index": 30,
      },
    },
    {
      selector: "edge.highlight",
      style: {
        width: 2.6,
        "line-color": "#B7D994",
        "target-arrow-color": "#B7D994",
        "text-opacity": 1,
        opacity: 1,
        "z-index": 25,
      },
    },
    {
      selector: "node.pulse",
      style: {
        "border-width": 3.5,
        "border-color": "#F0F7D8",
        "background-color": "data(color)",
      },
    },
    {
      selector: "node.path-end",
      style: {
        "border-width": 3,
        "border-color": "#E8C56A",
      },
    },
    {
      selector: ".labels-on",
      style: { "text-opacity": 1 },
    },
  ];
}
