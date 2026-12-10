/** Cytoscape engine: init / focus / path / expand / collapse / destroy (TS port of engine.js). */

import cytoscape, { type Core, type EventHandler, type NodeSingular } from "cytoscape";
import { prefersReducedMotion, cameraDurationMs } from "@/motion";
import { baseStyles, kindColor, kindShape, relColor, toElements } from "./graphTheme";
import type { GraphPayload, LayoutName, NeighborsPayload } from "./types";

type Listener = { event: string; selector: string | null; handler: EventHandler };

export interface PathResult {
  ok: boolean;
  reason?: string;
  hops?: number;
  edges?: number;
}

export interface MergeStats {
  addedNodes: number;
  addedEdges: number;
}

export interface CollapseResult {
  removed: number;
  note?: string;
}

export interface CytoscapeEngine {
  init: (payload: GraphPayload) => Core | null;
  getCy: () => Core | null;
  clearFocus: () => void;
  focusNode: (nodeOrId: string | NodeSingular, opts?: { animate?: boolean }) => NodeSingular | null;
  focusEdge: (edgeOrId: string | cytoscape.EdgeSingular, opts?: { animate?: boolean }) => cytoscape.EdgeSingular | null;
  highlightPath: (fromId: string, toId: string) => PathResult;
  runLayout: (name?: LayoutName | string) => void;
  applyFilters: (opts?: { kind?: string; relType?: string }) => void;
  searchNodes: (term: string) => cytoscape.NodeCollection | null;
  mergeNeighborhood: (payload: NeighborsPayload) => MergeStats;
  collapseNode: (centerId: string) => CollapseResult;
  fit: (padding?: number) => void;
  resize: () => void;
  snapshot: () => GraphPayload;
  destroy: (mark?: boolean) => void;
  on: (event: string, selector: string | null, handler: EventHandler) => void;
  stopLayoutsAndAnimations: () => void;
}

export function createCytoscapeEngine(container: HTMLElement): CytoscapeEngine {
  if (!container) throw new Error("graph_container_missing");

  let cy: Core | null = null;
  let destroyed = false;
  const reduced = prefersReducedMotion();
  const seedIds = new Set<string>();
  const expandedMap = new Map<string, Set<string>>();
  const listeners: Listener[] = [];
  let activeLayout: { stop: () => void; run: () => void } | null = null;

  function on(event: string, selector: string | null, handler: EventHandler) {
    if (!cy) return;
    if (selector) cy.on(event, selector, handler);
    else cy.on(event, handler);
    listeners.push({ event, selector, handler });
  }

  function stopLayoutsAndAnimations() {
    if (!cy) return;
    try {
      activeLayout?.stop();
    } catch {
      /* ignore */
    }
    activeLayout = null;
    try {
      cy.stop(true, true);
      cy.nodes().stop(true, true);
      cy.edges().stop(true, true);
    } catch {
      /* ignore */
    }
  }

  function syncEdgeLabels() {
    if (!cy) return;
    const show = cy.zoom() >= 1.05;
    cy.batch(() => {
      cy!.edges().forEach((ed) => {
        if (ed.hasClass("highlight") || ed.hasClass("hover")) {
          ed.style("text-opacity", 1);
        } else {
          ed.style("text-opacity", show ? 0.85 : 0);
        }
      });
    });
  }

  function unbindListeners() {
    if (!cy) return;
    try {
      listeners.forEach(({ event, selector, handler }) => {
        if (selector) cy!.off(event, selector, handler);
        else cy!.off(event, handler);
      });
    } catch {
      /* ignore */
    }
    listeners.length = 0;
  }

  function init(payload: GraphPayload): Core | null {
    if (destroyed) return null;
    destroy(false);
    destroyed = false;
    seedIds.clear();
    expandedMap.clear();
    for (const n of payload?.nodes || []) seedIds.add(n.id);

    cy = cytoscape({
      container,
      elements: toElements(payload || { nodes: [], edges: [] }) as unknown as cytoscape.ElementDefinition[],
      minZoom: 0.18,
      maxZoom: 2.6,
      wheelSensitivity: 0.2,
      boxSelectionEnabled: false,
      autoungrabify: false,
      style: baseStyles() as unknown as cytoscape.StylesheetStyle[],
      layout: {
        name: "cose",
        animate: !reduced,
        animationDuration: 680,
        nodeRepulsion: () => 9200,
        idealEdgeLength: () => 118,
        gravity: 0.18,
        numIter: 1000,
        padding: 40,
        componentSpacing: 48,
      } as cytoscape.LayoutOptions,
    });

    on("zoom", null, syncEdgeLabels);
    on("mouseover", "node", ((evt: cytoscape.EventObject) => {
      evt.target.addClass("hover");
    }) as EventHandler);
    on("mouseout", "node", ((evt: cytoscape.EventObject) => {
      evt.target.removeClass("hover");
    }) as EventHandler);
    on("mouseover", "edge", ((evt: cytoscape.EventObject) => {
      const ed = evt.target;
      ed.addClass("hover");
      ed.connectedNodes().addClass("hover");
    }) as EventHandler);
    on("mouseout", "edge", ((evt: cytoscape.EventObject) => {
      const ed = evt.target;
      ed.removeClass("hover");
      ed.connectedNodes().removeClass("hover");
    }) as EventHandler);
    syncEdgeLabels();
    return cy;
  }

  function getCy() {
    return cy;
  }

  function clearFocus() {
    if (!cy) return;
    cy.elements().removeClass("faded highlight pulse path-end hover");
  }

  function cameraDuration(node: NodeSingular) {
    if (!cy || reduced) return 1;
    try {
      const zoom = cy.zoom();
      const p = node.renderedPosition();
      const cx = cy.width() / 2;
      const cyh = cy.height() / 2;
      const dist = Math.hypot(p.x - cx, p.y - cyh) + Math.abs(zoom - 1.2) * 80;
      return cameraDurationMs(dist);
    } catch {
      return 400;
    }
  }

  function focusNode(
    nodeOrId: string | NodeSingular,
    { animate = true }: { animate?: boolean } = {},
  ): NodeSingular | null {
    if (!cy) return null;
    const node = typeof nodeOrId === "string" ? cy.getElementById(nodeOrId) : nodeOrId;
    if (!node || node.empty() || !node.isNode()) return null;
    clearFocus();
    const closed = node.closedNeighborhood();
    cy.elements().addClass("faded");
    closed.removeClass("faded").addClass("highlight");
    node.addClass("pulse");
    if (animate && !reduced) {
      cy.animate(
        { center: { eles: node }, zoom: Math.max(cy.zoom(), 1.2) },
        { duration: cameraDuration(node), easing: "ease-out-cubic" },
      );
    } else {
      cy.center(node);
    }
    return node as NodeSingular;
  }

  function focusEdge(
    edgeOrId: string | cytoscape.EdgeSingular,
    { animate = true }: { animate?: boolean } = {},
  ): cytoscape.EdgeSingular | null {
    if (!cy) return null;
    const edge = typeof edgeOrId === "string" ? cy.getElementById(edgeOrId) : edgeOrId;
    if (!edge || edge.empty() || !edge.isEdge()) return null;
    clearFocus();
    const bundle = edge.connectedNodes().union(edge);
    cy.elements().addClass("faded");
    bundle.removeClass("faded").addClass("highlight");
    edge.style("text-opacity", 1);
    if (animate && !reduced) {
      cy.animate({ fit: { eles: bundle, padding: 56 } }, { duration: 380 });
    }
    return edge as cytoscape.EdgeSingular;
  }

  function highlightPath(fromId: string, toId: string): PathResult {
    if (!cy) return { ok: false, reason: "no_graph" };
    const a = cy.getElementById(fromId);
    const b = cy.getElementById(toId);
    if (a.empty() || b.empty()) return { ok: false, reason: "missing_node" };
    const dijkstra = cy.elements().dijkstra({ root: a, directed: false });
    const path = dijkstra.pathTo(b);
    if (!path || path.empty() || path.length < 2) {
      return { ok: false, reason: "no_path" };
    }
    clearFocus();
    cy.elements().addClass("faded");
    path.removeClass("faded").addClass("highlight");
    a.addClass("path-end pulse");
    b.addClass("path-end");
    path.filter("edge").style("text-opacity", 1);
    if (!reduced) {
      cy.animate({ fit: { eles: path, padding: 60 } }, { duration: 420 });
    } else {
      cy.fit(path, 60);
    }
    return { ok: true, hops: path.nodes().length - 1, edges: path.edges().length };
  }

  function runLayout(name: LayoutName | string = "cose") {
    if (!cy) return;
    stopLayoutsAndAnimations();
    const opts: Record<string, unknown> = {
      name,
      animate: !reduced,
      animationDuration: 520,
      fit: true,
      padding: 36,
    };
    if (name === "circle") opts.spacingFactor = 1.25;
    if (name === "concentric") {
      opts.equidistant = true;
      opts.minNodeSpacing = 28;
      opts.levelWidth = () => 2;
    }
    if (name === "breadthfirst") {
      opts.directed = true;
      opts.spacingFactor = 1.35;
      opts.avoidOverlap = true;
    }
    if (name === "cose" || name === "cose-bilkent") {
      opts.name = "cose";
      opts.nodeRepulsion = () => 9200;
      opts.idealEdgeLength = () => 118;
      opts.componentSpacing = 48;
      opts.numIter = 900;
    }
    activeLayout = cy.layout(opts as unknown as cytoscape.LayoutOptions);
    activeLayout.run();
  }

  function applyFilters({ kind = "", relType = "" }: { kind?: string; relType?: string } = {}) {
    if (!cy) return;
    cy.batch(() => {
      cy!.nodes().forEach((n) => {
        const show = !kind || n.data("kind") === kind;
        n.style("display", show ? "element" : "none");
      });
      cy!.edges().forEach((ed) => {
        const typeOk = !relType || ed.data("type") === relType;
        const s = ed.source();
        const t = ed.target();
        const endsOk =
          s.style("display") !== "none" && t.style("display") !== "none";
        ed.style("display", typeOk && endsOk ? "element" : "none");
      });
    });
  }

  function searchNodes(term: string) {
    if (!cy) return null;
    const q = String(term || "").trim().toLowerCase();
    if (!q) return cy.collection() as cytoscape.NodeCollection;
    return cy.nodes().filter((n) => {
      const label = String(n.data("label") || "").toLowerCase();
      const meta = (n.data("meta") || {}) as { aliases?: string[] };
      const aliases = (meta.aliases || []).join(" ").toLowerCase();
      return label.includes(q) || aliases.includes(q);
    });
  }

  function mergeNeighborhood(payload: NeighborsPayload): MergeStats {
    if (!cy || !payload) return { addedNodes: 0, addedEdges: 0 };
    const centerId = payload.center || "";
    const freshNodes: Array<{
      group: "nodes";
      data: Record<string, unknown>;
      position?: { x: number; y: number };
    }> = [];
    const freshEdges: Array<{ group: "edges"; data: Record<string, unknown> }> = [];
    const addedIds = new Set<string>();

    for (const n of payload.nodes || []) {
      if (cy.getElementById(n.id).nonempty()) continue;
      const kind = n.kind || "auto";
      freshNodes.push({
        group: "nodes",
        data: {
          id: n.id,
          label: n.name,
          kind,
          color: n.color || kindColor(kind),
          shape: kindShape(kind),
          size: n.size || 26,
          degree: n.degree || 1,
          meta: n,
          expanded: true,
        },
      });
      addedIds.add(n.id);
    }
    for (const e of payload.edges || []) {
      if (cy.getElementById(e.id).nonempty()) continue;
      const srcOk =
        cy.getElementById(e.source).nonempty() ||
        freshNodes.some((x) => x.data.id === e.source);
      const tgtOk =
        cy.getElementById(e.target).nonempty() ||
        freshNodes.some((x) => x.data.id === e.target);
      if (!srcOk || !tgtOk) continue;
      freshEdges.push({
        group: "edges",
        data: {
          id: e.id,
          source: e.source,
          target: e.target,
          label: e.label || e.type_label || e.type || "",
          type: e.type || "",
          weak: !!e.weak,
          confidence: e.confidence || 0,
          lineColor: relColor(e.type, e.weak),
          meta: e,
        },
      });
    }
    if (!freshNodes.length && !freshEdges.length) {
      return { addedNodes: 0, addedEdges: 0 };
    }
    const center = centerId ? cy.getElementById(centerId) : null;
    const basePos =
      center && center.nonempty() ? center.position() : { x: 0, y: 0 };
    freshNodes.forEach((n, i) => {
      const ang = (Math.PI * 2 * i) / Math.max(1, freshNodes.length);
      n.position = {
        x: basePos.x + Math.cos(ang) * 130,
        y: basePos.y + Math.sin(ang) * 130,
      };
    });
    // Stable expand: place locally — never re-layout the whole graph.
    cy.add([...freshNodes, ...freshEdges] as cytoscape.ElementDefinition[]);
    if (centerId && addedIds.size) {
      const bag = expandedMap.get(centerId) || new Set<string>();
      addedIds.forEach((id) => bag.add(id));
      expandedMap.set(centerId, bag);
    }
    if (!reduced && freshNodes.length) {
      freshNodes.forEach((n) => {
        const el = cy!.getElementById(String(n.data.id));
        if (el.empty()) return;
        const target = n.position!;
        el.position(basePos);
        el.animate({ position: target }, { duration: 420, easing: "ease-out-cubic" });
      });
    }
    syncEdgeLabels();
    return { addedNodes: freshNodes.length, addedEdges: freshEdges.length };
  }

  function collapseNode(centerId: string): CollapseResult {
    if (!cy || !centerId) return { removed: 0 };
    const bag = expandedMap.get(centerId);
    if (!bag || !bag.size) {
      return { removed: 0, note: "无可折叠的展开节点" };
    }
    const removable: string[] = [];
    bag.forEach((id) => {
      if (seedIds.has(id)) return;
      const n = cy!.getElementById(id);
      if (n.empty()) return;
      const others = n
        .neighborhood("node")
        .filter((x) => x.id() !== centerId && seedIds.has(x.id()));
      if (others.nonempty()) return;
      removable.push(id);
    });
    if (!removable.length) return { removed: 0, note: "邻域节点仍与种子图相连" };
    const toRemove = cy.collection();
    removable.forEach((id) => {
      toRemove.merge(cy!.getElementById(id));
    });
    cy.remove(toRemove);
    expandedMap.delete(centerId);
    return { removed: removable.length };
  }

  function fit(padding = 40) {
    if (!cy) return;
    cy.fit(undefined, padding);
  }

  function resize() {
    if (!cy) return;
    cy.resize();
  }

  function snapshot(): GraphPayload {
    if (!cy) return { nodes: [], edges: [], meta: {} };
    return {
      nodes: cy.nodes().map((n) => {
        const meta = (n.data("meta") || {}) as Record<string, unknown>;
        return {
          id: n.id(),
          name: String(n.data("label") || ""),
          kind: String(n.data("kind") || ""),
          color: String(n.data("color") || ""),
          size: Number(n.data("size") || 28),
          degree: Number(n.data("degree") || 0),
          source: String(meta.source || ""),
          position: n.position(),
        };
      }),
      edges: cy.edges().map((e) => ({
        id: e.id(),
        source: String(e.data("source")),
        target: String(e.data("target")),
        type: String(e.data("type") || ""),
        type_label: String(e.data("label") || ""),
        weak: !!e.data("weak"),
      })),
      meta: {
        node_count: cy.nodes().length,
        edge_count: cy.edges().length,
      },
    };
  }

  function destroy(mark = true) {
    stopLayoutsAndAnimations();
    if (cy) {
      unbindListeners();
      try {
        cy.destroy();
      } catch {
        /* ignore */
      }
      cy = null;
    }
    if (mark) destroyed = true;
  }

  return {
    init,
    getCy,
    clearFocus,
    focusNode,
    focusEdge,
    highlightPath,
    runLayout,
    applyFilters,
    searchNodes,
    mergeNeighborhood,
    collapseNode,
    fit,
    resize,
    snapshot,
    destroy,
    on,
    stopLayoutsAndAnimations,
  };
}
