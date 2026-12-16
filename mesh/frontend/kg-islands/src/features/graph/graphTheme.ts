/** Visual tokens for Mesh KG explorer canvas — Spatial Intelligence v2 */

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

/** Low-saturation Spatial Intelligence palette (matches Art Direction). */
export const KIND_COLOR: Record<string, string> = {
  company: "#174B3D",
  person: "#5D9277",
  team: "#6B8F71",
  product: "#8FAE7E",
  project: "#A3B18A",
  issue: "#78827C",
  tech: "#6B8F71",
  capital: "#8FAE7E",
  event: "#78827C",
  auto: "#9AA59C",
  other: "#9AA59C",
  unknown: "#B0B8B2",
};

export const REL_COLOR: Record<string, string> = {
  cross_team_sync: "rgba(126, 176, 148, 0.55)",
  cross_team_gap: "rgba(166, 132, 58, 0.55)",
  member_of: "rgba(107, 143, 113, 0.5)",
  mentioned_in: "rgba(143, 163, 168, 0.5)",
  works_with: "rgba(93, 146, 119, 0.52)",
  external_weak: "rgba(184, 149, 106, 0.48)",
};

export const REL_COLOR_FALLBACK = "rgba(180, 200, 188, 0.32)";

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
    const size = Math.max(22, Math.min(52, Number(n.size) || 28));
    elements.push({
      group: "nodes",
      data: {
        id: n.id,
        label: n.name,
        kind,
        color,
        shape: kindShape(kind),
        size,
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

/**
 * Canvas stylesheet v2 — quieter defaults, editorial selection, soft focus fade.
 * Progressive disclosure: edge labels off until hover/highlight/zoom.
 */
export function baseStyles() {
  return [
    {
      selector: "node",
      style: {
        "background-color": "data(color)",
        "background-opacity": 0.92,
        shape: "data(shape)",
        label: "data(label)",
        color: "rgba(236, 242, 238, 0.92)",
        "font-size": 10.5,
        "font-weight": 500,
        "font-family": "Switzer, Noto Sans SC, sans-serif",
        "text-valign": "bottom",
        "text-margin-y": 10,
        "text-max-width": 88,
        "text-wrap": "ellipsis",
        "text-outline-width": 2.5,
        "text-outline-color": "rgba(8, 12, 10, 0.88)",
        "text-opacity": 0.88,
        width: "data(size)",
        height: "data(size)",
        "border-width": 1.25,
        "border-color": "rgba(255,255,255,0.18)",
        "border-opacity": 1,
        "overlay-opacity": 0,
        "transition-property":
          "opacity, width, height, border-width, border-color, background-opacity, text-opacity",
        "transition-duration": "180ms",
      },
    },
    {
      selector: "node.hover",
      style: {
        "border-width": 2,
        "border-color": "rgba(232, 239, 233, 0.7)",
        "background-opacity": 1,
        "text-opacity": 1,
        width: (ele: { data: (k: string) => unknown }) =>
          Math.min(56, (Number(ele.data("size")) || 28) * 1.12),
        height: (ele: { data: (k: string) => unknown }) =>
          Math.min(56, (Number(ele.data("size")) || 28) * 1.12),
        "z-index": 20,
      },
    },
    {
      selector: "edge",
      style: {
        width: 1.05,
        "line-color": "data(lineColor)",
        "target-arrow-color": "data(lineColor)",
        "target-arrow-shape": "triangle",
        "curve-style": "bezier",
        "control-point-step-size": 52,
        "arrow-scale": 0.55,
        label: "data(label)",
        "font-size": 8,
        "font-family": "Switzer, Noto Sans SC, sans-serif",
        color: "rgba(220,230,224,0.72)",
        "text-rotation": "autorotate",
        "text-margin-y": -9,
        "text-outline-width": 2,
        "text-outline-color": "rgba(8,12,10,0.9)",
        "text-opacity": 0,
        opacity: 0.72,
        "transition-property": "opacity, width, line-color, text-opacity, target-arrow-color",
        "transition-duration": "160ms",
      },
    },
    {
      selector: "edge[weak]",
      style: {
        "line-style": "dashed",
        "line-dash-pattern": [5, 5],
        opacity: 0.45,
      },
    },
    {
      selector: "edge.hover",
      style: {
        width: 2,
        "text-opacity": 1,
        color: "#E8EFE9",
        opacity: 1,
        "z-index": 15,
      },
    },
    {
      selector: ".faded",
      style: { opacity: 0.08, "text-opacity": 0.04 },
    },
    {
      selector: "node.highlight",
      style: {
        "border-width": 2.5,
        "border-color": "rgba(214, 228, 196, 0.95)",
        "background-opacity": 1,
        "text-opacity": 1,
        "z-index": 30,
      },
    },
    {
      selector: "edge.highlight",
      style: {
        width: 2.2,
        "line-color": "rgba(183, 217, 148, 0.92)",
        "target-arrow-color": "rgba(183, 217, 148, 0.92)",
        "text-opacity": 1,
        opacity: 1,
        "z-index": 25,
      },
    },
    {
      selector: "node.pulse",
      style: {
        "border-width": 3,
        "border-color": "rgba(246, 245, 241, 0.95)",
        "background-opacity": 1,
        "text-opacity": 1,
        "z-index": 40,
      },
    },
    {
      selector: "node.path-end",
      style: {
        "border-width": 2.75,
        "border-color": "rgba(230, 197, 106, 0.95)",
        "z-index": 35,
      },
    },
    {
      selector: ".labels-on",
      style: { "text-opacity": 1 },
    },
  ];
}
