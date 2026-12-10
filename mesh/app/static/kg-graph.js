/* Cytoscape-based Mesh KG explorer */
(function () {
  "use strict";
  var el = document.getElementById("kgCy");
  var raw = document.getElementById("kgGraphData");
  if (!el || !raw || typeof cytoscape === "undefined") return;

  var payload = {};
  try { payload = JSON.parse(raw.textContent || "{}"); } catch (_) { payload = { nodes: [], edges: [] }; }

  var elements = [];
  (payload.nodes || []).forEach(function (n) {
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
  });
  (payload.edges || []).forEach(function (e) {
    elements.push({
      group: "edges",
      data: {
        id: e.id,
        source: e.source,
        target: e.target,
        label: e.label || e.type || "",
        type: e.type || "",
        weak: !!e.weak,
        confidence: e.confidence || 0,
        meta: e,
      },
    });
  });

  var cy = cytoscape({
    container: el,
    elements: elements,
    minZoom: 0.25,
    maxZoom: 2.8,
    wheelSensitivity: 0.25,
    style: [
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
          "transition-property": "opacity, width, height, border-width",
          "transition-duration": "180ms",
        },
      },
      {
        selector: "edge",
        style: {
          width: 1.4,
          "line-color": "rgba(180, 210, 190, 0.35)",
          "target-arrow-color": "rgba(180, 210, 190, 0.45)",
          "target-arrow-shape": "triangle",
          "curve-style": "bezier",
          "arrow-scale": 0.75,
          label: "data(label)",
          "font-size": 9,
          color: "rgba(220,230,224,0.55)",
          "text-rotation": "autorotate",
          "text-margin-y": -6,
          opacity: 0.85,
        },
      },
      {
        selector: "edge[weak]",
        style: {
          "line-style": "dashed",
          "line-color": "rgba(210, 180, 120, 0.4)",
        },
      },
      {
        selector: ".faded",
        style: { opacity: 0.18 },
      },
      {
        selector: ".highlight",
        style: {
          "border-width": 3,
          "border-color": "#C6E2A8",
          "z-index": 999,
        },
      },
      {
        selector: "edge.highlight",
        style: {
          width: 2.4,
          "line-color": "#9BC47E",
          "target-arrow-color": "#9BC47E",
          opacity: 1,
          color: "#DCE8D4",
        },
      },
    ],
    layout: {
      name: "cose",
      animate: !window.matchMedia("(prefers-reduced-motion: reduce)").matches,
      animationDuration: 650,
      nodeRepulsion: 6500,
      idealEdgeLength: 90,
      gravity: 0.25,
      numIter: 800,
      padding: 28,
    },
  });

  var detail = document.getElementById("kgDetail");
  function setDetail(html) {
    if (detail) detail.innerHTML = html;
  }

  function clearFocus() {
    cy.elements().removeClass("faded highlight");
  }

  function focusNode(node) {
    clearFocus();
    var closed = node.closedNeighborhood();
    cy.elements().addClass("faded");
    closed.removeClass("faded").addClass("highlight");
    var d = node.data("meta") || {};
    setDetail(
      "<div class='k'>实体</div><h3>" +
        escapeHtml(d.name || node.data("label")) +
        "</h3>" +
        "<div class='k'>类型</div><p>" +
        escapeHtml(d.kind_label || d.kind || "—") +
        "</div>" +
        "<div class='k'>关联度</div><p>" +
        (d.degree || node.data("degree") || 0) +
        "</p>" +
        "<div class='k'>首次出现</div><p>" +
        escapeHtml(d.first_issue || "—") +
        "</p>" +
        "<div style='margin-top:12px'><a class='kg-btn' href='/admin/kg/entities/" +
        encodeURIComponent(d.id || node.id()) +
        "'>打开实体详情</a></div>"
    );
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  cy.on("tap", "node", function (evt) {
    focusNode(evt.target);
  });
  cy.on("tap", function (evt) {
    if (evt.target === cy) {
      clearFocus();
      setDetail("<p class='kg-muted'>点击节点查看详情。拖拽画布平移，滚轮缩放。</p>");
    }
  });

  function runLayout(name) {
    var opts = { name: name, animate: true, animationDuration: 500, fit: true, padding: 28 };
    if (name === "circle") opts.spacingFactor = 1.15;
    if (name === "breadthfirst") {
      opts.directed = true;
      opts.spacingFactor = 1.2;
    }
    if (name === "cose") {
      opts.nodeRepulsion = 6500;
      opts.idealEdgeLength = 90;
    }
    cy.layout(opts).run();
  }

  var q = document.getElementById("kgGraphSearch");
  if (q) {
    q.addEventListener("keydown", function (e) {
      if (e.key !== "Enter") return;
      var term = (q.value || "").trim().toLowerCase();
      if (!term) return;
      var hit = cy.nodes().filter(function (n) {
        return String(n.data("label") || "").toLowerCase().indexOf(term) >= 0;
      });
      if (hit.length) {
        focusNode(hit[0]);
        cy.animate({ center: { eles: hit[0] }, zoom: Math.max(cy.zoom(), 1.15) }, { duration: 420 });
      }
    });
  }

  var kindSel = document.getElementById("kgKindFilter");
  if (kindSel) {
    kindSel.addEventListener("change", function () {
      var v = kindSel.value;
      cy.batch(function () {
        cy.nodes().forEach(function (n) {
          var show = !v || n.data("kind") === v;
          n.style("display", show ? "element" : "none");
        });
        cy.edges().forEach(function (ed) {
          var s = ed.source();
          var t = ed.target();
          var show = s.style("display") !== "none" && t.style("display") !== "none";
          ed.style("display", show ? "element" : "none");
        });
      });
    });
  }

  document.querySelectorAll("[data-kg-layout]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      runLayout(btn.getAttribute("data-kg-layout") || "cose");
    });
  });
  var fitBtn = document.getElementById("kgFit");
  if (fitBtn) fitBtn.addEventListener("click", function () { cy.fit(undefined, 36); });
  var clearBtn = document.getElementById("kgClearFocus");
  if (clearBtn) {
    clearBtn.addEventListener("click", function () {
      clearFocus();
      setDetail("<p class='kg-muted'>点击节点查看详情。拖拽画布平移，滚轮缩放。</p>");
    });
  }

  window.MeshKgCy = cy;
})();
