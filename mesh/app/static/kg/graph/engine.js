/** Cytoscape engine wrapper: init / setData / focus / expand / destroy. */

import { prefersReducedMotion } from "./util.js";

function toElements(payload) {
  const elements = [];
  for (const n of payload.nodes || []) {
    elements.push({
      group: "nodes",
      data: {
        id: n.id,
        label: n.name,
        kind: n.kind || "auto",
        color: n.color || "#9AA59C",
        size: n.size || 28,
        degree: n.degree || 0,
        meta: n,
      },
    });
  }
  for (const e of payload.edges || []) {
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
        label: "data(label)",
        color: "#E8F0EC",
        "font-size": 11,
        "font-family": "Switzer, Noto Sans SC, sans-serif",
        "text-valign": "bottom",
        "text-margin-y": 6,
        "text-outline-width": 2,
        "text-outline-color": "#0F1714",
        width: "data(size)",
        height: "data(size)",
        "border-width": 1.5,
        "border-color": "rgba(255,255,255,0.22)",
        "overlay-opacity": 0,
        "transition-property": "opacity, width, height, border-width, border-color",
        "transition-duration": "160ms",
      },
    },
    {
      selector: "node:active",
      style: {
        "overlay-opacity": 0.08,
        "overlay-color": "#C6E2A8",
      },
    },
    {
      selector: "edge",
      style: {
        width: 1.35,
        "line-color": "rgba(180, 210, 190, 0.34)",
        "target-arrow-color": "rgba(180, 210, 190, 0.45)",
        "target-arrow-shape": "triangle",
        "curve-style": "bezier",
        "arrow-scale": 0.72,
        label: "data(label)",
        "font-size": 9,
        color: "rgba(220,230,224,0.52)",
        "text-rotation": "autorotate",
        "text-margin-y": -6,
        opacity: 0.88,
        "transition-property": "opacity, line-color, width",
        "transition-duration": "160ms",
      },
    },
    {
      selector: "edge[weak]",
      style: {
        "line-style": "dashed",
        "line-color": "rgba(210, 180, 120, 0.42)",
      },
    },
    {
      selector: ".faded",
      style: { opacity: 0.16 },
    },
    {
      selector: "node.highlight",
      style: {
        "border-width": 3,
        "border-color": "#C6E2A8",
        "z-index": 999,
      },
    },
    {
      selector: "edge.highlight",
      style: {
        width: 2.5,
        "line-color": "#9BC47E",
        "target-arrow-color": "#9BC47E",
        opacity: 1,
        color: "#DCE8D4",
        "z-index": 998,
      },
    },
    {
      selector: "node.pulse",
      style: {
        "border-width": 4,
        "border-color": "#E4F2C8",
      },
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

  function init(payload) {
    if (destroyed) return null;
    destroy();
    destroyed = false;
    cy = cyFactory({
      container,
      elements: toElements(payload || { nodes: [], edges: [] }),
      minZoom: 0.2,
      maxZoom: 2.8,
      wheelSensitivity: 0.22,
      boxSelectionEnabled: false,
      autoungrabify: false,
      style: baseStyles(),
      layout: {
        name: "cose",
        animate: !reduced,
        animationDuration: 620,
        nodeRepulsion: 6800,
        idealEdgeLength: 96,
        gravity: 0.22,
        numIter: 850,
        padding: 32,
      },
    });
    return cy;
  }

  function getCy() {
    return cy;
  }

  function clearFocus() {
    if (!cy) return;
    cy.elements().removeClass("faded highlight pulse");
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
        { center: { eles: node }, zoom: Math.max(cy.zoom(), 1.12) },
        { duration: 380 }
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
    if (animate && !reduced) {
      cy.animate({ fit: { eles: bundle, padding: 48 } }, { duration: 360 });
    }
    return edge;
  }

  function runLayout(name = "cose") {
    if (!cy) return;
    const opts = {
      name,
      animate: !reduced,
      animationDuration: 480,
      fit: true,
      padding: 30,
    };
    if (name === "circle") opts.spacingFactor = 1.15;
    if (name === "breadthfirst") {
      opts.directed = true;
      opts.spacingFactor = 1.2;
    }
    if (name === "cose") {
      opts.nodeRepulsion = 6800;
      opts.idealEdgeLength = 96;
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
    if (!cy) return cy ? cy.collection() : null;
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
    const freshNodes = [];
    const freshEdges = [];
    for (const n of payload.nodes || []) {
      if (cy.getElementById(n.id).nonempty()) continue;
      freshNodes.push({
        group: "nodes",
        data: {
          id: n.id,
          label: n.name,
          kind: n.kind || "auto",
          color: n.color || "#9AA59C",
          size: n.size || 26,
          degree: n.degree || 1,
          meta: n,
        },
        position: undefined,
      });
    }
    for (const e of payload.edges || []) {
      if (cy.getElementById(e.id).nonempty()) continue;
      if (cy.getElementById(e.source).empty() && !freshNodes.some((x) => x.data.id === e.source)) {
        continue;
      }
      if (cy.getElementById(e.target).empty() && !freshNodes.some((x) => x.data.id === e.target)) {
        continue;
      }
      // ensure endpoints exist (may be added in same batch)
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
          meta: e,
        },
      });
    }
    if (!freshNodes.length && !freshEdges.length) {
      return { addedNodes: 0, addedEdges: 0 };
    }
    const center = payload.center ? cy.getElementById(payload.center) : null;
    const basePos = center && center.nonempty() ? center.position() : { x: 0, y: 0 };
    freshNodes.forEach((n, i) => {
      const ang = (Math.PI * 2 * i) / Math.max(1, freshNodes.length);
      n.position = {
        x: basePos.x + Math.cos(ang) * 110,
        y: basePos.y + Math.sin(ang) * 110,
      };
    });
    cy.add(freshNodes.concat(freshEdges));
    if (!reduced) {
      cy.layout({
        name: "cose",
        animate: true,
        animationDuration: 420,
        fit: false,
        nodeRepulsion: 5200,
        idealEdgeLength: 88,
        numIter: 400,
        padding: 24,
      }).run();
    }
    return { addedNodes: freshNodes.length, addedEdges: freshEdges.length };
  }

  function fit(padding = 36) {
    if (!cy) return;
    cy.fit(undefined, padding);
  }

  function destroy() {
    if (cy) {
      try {
        cy.destroy();
      } catch (_) {}
      cy = null;
    }
    destroyed = true;
  }

  return {
    init,
    getCy,
    clearFocus,
    focusNode,
    focusEdge,
    runLayout,
    applyFilters,
    searchNodes,
    mergeNeighborhood,
    fit,
    destroy,
  };
}
