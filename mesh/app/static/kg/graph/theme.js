/** Visual tokens for Mesh KG explorer canvas (not CSS admin chrome). */

export const KIND_SHAPE = {
  company: "round-rectangle",
  person: "ellipse",
  team: "hexagon",
  product: "round-rectangle",
  project: "diamond",
  issue: "round-rectangle",
  auto: "ellipse",
  unknown: "ellipse",
};

export const KIND_COLOR = {
  company: "#2F6B56",
  person: "#5D9277",
  team: "#6B8F71",
  product: "#8FAE7E",
  project: "#A3B18A",
  issue: "#78827C",
  auto: "#9AA59C",
  unknown: "#B0B8B2",
};

export const REL_COLOR = {
  cross_team_sync: "rgba(126, 176, 148, 0.72)",
  cross_team_gap: "rgba(196, 163, 90, 0.75)",
  member_of: "rgba(107, 143, 113, 0.7)",
  mentioned_in: "rgba(143, 163, 168, 0.7)",
  works_with: "rgba(93, 146, 119, 0.72)",
  external_weak: "rgba(184, 149, 106, 0.7)",
};

export const REL_COLOR_FALLBACK = "rgba(180, 210, 190, 0.4)";

export function kindShape(kind) {
  return KIND_SHAPE[kind] || KIND_SHAPE.auto;
}

export function kindColor(kind, fallback) {
  return KIND_COLOR[kind] || fallback || KIND_COLOR.auto;
}

export function relColor(type, weak) {
  if (weak) return REL_COLOR.external_weak;
  return REL_COLOR[type] || REL_COLOR_FALLBACK;
}

export function summarizeGraph(payload) {
  const nodes = payload?.nodes || [];
  const edges = payload?.edges || [];
  const kinds = {};
  const rels = {};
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
    liveNodes: payload?.meta?.live_nodes ?? nodes.filter((n) => n.source === "live").length,
    derivedNodes: payload?.meta?.derived_nodes ?? nodes.filter((n) => n.source === "derived").length,
    kindDist,
    relDist,
    dataNote: payload?.meta?.data_note || "",
    generatedAt: payload?.meta?.generated_at || "",
  };
}
