/** Cytoscape engine: init / focus / path / expand / collapse / destroy. */

import { prefersReducedMotion } from "./util.js";
import { kindColor, kindShape, relColor } from "./theme.js";

function toElements(payload) {
  const elements = [];
  for (const n of payload.nodes || []) {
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
    });
  }
  for (const e of payload.edges || []) {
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

function baseStyles() {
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
        "transition-property": "opacity, width, height, border-width, border-color, background-color",
        "transition-duration": "150ms",
      },
    },
    {
      selector: "node.hover",
      style: {
        "border-width": 2.5,
        "border-color": "rgba(230, 242, 210, 0.88)",
        width: (ele) => Math.min(54, (Number(ele.data("size")) || 28) * 1.14),
        height: (ele) => Math.min(54, (Number(ele.data("size")) || 28) * 1.14),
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

export function createEngine(container, cytoscapeFactory) {
  if (!container) throw new Error("graph_container_missing");
  const cyFactory = cytoscapeFactory || window.cytoscape;
  if (typeof cyFactory !== "function") throw new Error("cytoscape_unavailable");

  let cy = null;
  let destroyed = false;
  const reduced = prefersReducedMotion();
  /** @type {Set<string>} */
  const seedIds = new Set();
  /** @type {Map<string, Set<string>>} center -> expanded node ids */
  const expandedMap = new Map();
  const listeners = [];

  function on(event, selector, handler) {
    if (!cy) return;
    if (selector) cy.on(event, selector, handler);
    else cy.on(event, handler);
    listeners.push({ event, selector, handler });
  }

  function syncEdgeLabels() {
    if (!cy) return;
    const show = cy.zoom() >= 1.05;
    cy.batch(() => {
      cy.edges().forEach((ed) => {
        if (ed.hasClass("highlight") || ed.hasClass("hover")) {
          ed.style("text-opacity", 1);
        } else {
          ed.style("text-opacity", show ? 0.85 : 0);
        }
      });
    });
  }

  function init(payload) {
    if (destroyed) return null;
    destroy(false);
    destroyed = false;
    seedIds.clear();
    expandedMap.clear();
    for (const n of payload?.nodes || []) seedIds.add(n.id);

    cy = cyFactory({
      container,
      elements: toElements(payload || { nodes: [], edges: [] }),
      minZoom: 0.18,
      maxZoom: 2.6,
      wheelSensitivity: 0.2,
      boxSelectionEnabled: false,
      autoungrabify: false,
      style: baseStyles(),
      layout: {
        name: "cose",
        animate: !reduced,
        animationDuration: 680,
        nodeRepulsion: 9200,
        idealEdgeLength: 118,
        gravity: 0.18,
        numIter: 1000,
        padding: 40,
        componentSpacing: 48,
      },
    });

    on("zoom", null, syncEdgeLabels);
    on("mouseover", "node", (evt) => {
      evt.target.addClass("hover");
    });
    on("mouseout", "node", (evt) => {
      evt.target.removeClass("hover");
    });
    on("mouseover", "edge", (evt) => {
      const ed = evt.target;
      ed.addClass("hover");
      ed.connectedNodes().addClass("hover");
    });
    on("mouseout", "edge", (evt) => {
      const ed = evt.target;
      ed.removeClass("hover");
      ed.connectedNodes().removeClass("hover");
    });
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

  function cameraDuration(node) {
    if (!cy || reduced) return 1;
    try {
      const pan = cy.pan();
      const zoom = cy.zoom();
      const p = node.renderedPosition();
      const cx = cy.width() / 2;
      const cyh = cy.height() / 2;
      const dist = Math.hypot(p.x - cx, p.y - cyh) + Math.abs(zoom - 1.2) * 80;
      return Math.max(280, Math.min(520, 260 + dist * 0.35));
    } catch (_) {
      return 400;
    }
  }

  function focusNode(nodeOrId, { animate = true } = {}) {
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
        { duration: cameraDuration(node), easing: "ease-out-cubic" }
      );
    } else {
      cy.center(node);
    }
    return node;
  }

  function focusEdge(edgeOrId, { animate = true } = {}) {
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
    return edge;
  }

  function highlightPath(fromId, toId) {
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

  function runLayout(name = "cose") {
    if (!cy) return;
    const opts = {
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
      opts.nodeRepulsion = 9200;
      opts.idealEdgeLength = 118;
      opts.componentSpacing = 48;
      opts.numIter = 900;
    }
    cy.layout(opts).run();
  }

  function applyFilters({ kind = "", relType = "" } = {}) {
    if (!cy) return;
    cy.batch(() => {
      cy.nodes().forEach((n) => {
        const show = !kind || n.data("kind") === kind;
        n.style("display", show ? "element" : "none");
      });
      cy.edges().forEach((ed) => {
        const typeOk = !relType || ed.data("type") === relType;
        const s = ed.source();
        const t = ed.target();
        const endsOk =
          s.style("display") !== "none" && t.style("display") !== "none";
        ed.style("display", typeOk && endsOk ? "element" : "none");
      });
    });
  }

  function searchNodes(term) {
    if (!cy) return null;
    const q = String(term || "").trim().toLowerCase();
    if (!q) return cy.collection();
    return cy.nodes().filter((n) => {
      const label = String(n.data("label") || "").toLowerCase();
      const meta = n.data("meta") || {};
      const aliases = (meta.aliases || []).join(" ").toLowerCase();
      return label.includes(q) || aliases.includes(q);
    });
  }

  function mergeNeighborhood(payload) {
    if (!cy || !payload) return { addedNodes: 0, addedEdges: 0 };
    const centerId = payload.center || "";
    const freshNodes = [];
    const freshEdges = [];
    const addedIds = new Set();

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
        cy.getElementById(e.source).nonempty() || freshNodes.some((x) => x.data.id === e.source);
      const tgtOk =
        cy.getElementById(e.target).nonempty() || freshNodes.some((x) => x.data.id === e.target);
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
    const basePos = center && center.nonempty() ? center.position() : { x: 0, y: 0 };
    freshNodes.forEach((n, i) => {
      const ang = (Math.PI * 2 * i) / Math.max(1, freshNodes.length);
      n.position = {
        x: basePos.x + Math.cos(ang) * 130,
        y: basePos.y + Math.sin(ang) * 130,
      };
    });
    // Stable expand: place locally — never re-layout the whole graph.
    cy.add(freshNodes.concat(freshEdges));
    if (centerId && addedIds.size) {
      const bag = expandedMap.get(centerId) || new Set();
      addedIds.forEach((id) => bag.add(id));
      expandedMap.set(centerId, bag);
    }
    if (!reduced && freshNodes.length) {
      freshNodes.forEach((n) => {
        const el = cy.getElementById(n.data.id);
        if (el.empty()) return;
        const target = n.position;
        el.position(basePos);
        el.animate(
          { position: target },
          { duration: 420, easing: "ease-out-cubic" }
        );
      });
    }
    syncEdgeLabels();
    return { addedNodes: freshNodes.length, addedEdges: freshEdges.length };
  }

  function collapseNode(centerId) {
    if (!cy || !centerId) return { removed: 0 };
    const bag = expandedMap.get(centerId);
    if (!bag || !bag.size) {
      // fallback: hide non-neighborhood temporarily via focus only
      return { removed: 0, note: "无可折叠的展开节点" };
    }
    const removable = [];
    bag.forEach((id) => {
      if (seedIds.has(id)) return;
      const n = cy.getElementById(id);
      if (n.empty()) return;
      // only remove if no other seed neighbor besides center
      const others = n.neighborhood("node").filter((x) => x.id() !== centerId && seedIds.has(x.id()));
      if (others.nonempty()) return;
      removable.push(id);
    });
    if (!removable.length) return { removed: 0, note: "邻域节点仍与种子图相连" };
    cy.remove(removable.map((id) => cy.getElementById(id)));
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

  function snapshot() {
    if (!cy) return { nodes: [], edges: [], meta: {} };
    return {
      nodes: cy.nodes().map((n) => ({
        id: n.id(),
        name: n.data("label"),
        kind: n.data("kind"),
        color: n.data("color"),
        size: n.data("size"),
        degree: n.data("degree"),
        source: (n.data("meta") || {}).source,
        position: n.position(),
      })),
      edges: cy.edges().map((e) => ({
        id: e.id(),
        source: e.data("source"),
        target: e.data("target"),
        type: e.data("type"),
        type_label: e.data("label"),
        weak: e.data("weak"),
      })),
      meta: {
        node_count: cy.nodes().length,
        edge_count: cy.edges().length,
      },
    };
  }

  function destroy(mark = true) {
    if (cy) {
      try {
        listeners.forEach(({ event, selector, handler }) => {
          if (selector) cy.off(event, selector, handler);
          else cy.off(event, handler);
        });
      } catch (_) {}
      listeners.length = 0;
      try {
        cy.destroy();
      } catch (_) {}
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
  };
}
