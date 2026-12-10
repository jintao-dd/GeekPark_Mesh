/**
 * Mesh KG Spatial Explorer — product entry (ESM).
 */
import { fetchEntity, fetchNeighbors, fetchRelation } from "./api.js";
import { createEngine } from "./engine.js";
import { createMinimap } from "./minimap.js";
import { createPanel } from "./panel.js";
import { summarizeGraph } from "./theme.js";
import { escapeHtml, parseJsonScript, qs } from "./util.js";

function setStageState(stage, state, message) {
  if (!stage) return;
  let overlay = stage.querySelector(".kg-graph-overlay");
  if (!state) {
    if (overlay && !stage.classList.contains("is-empty")) overlay.remove();
    stage.classList.remove("is-loading", "is-error");
    return;
  }
  if (!overlay) {
    overlay = document.createElement("div");
    overlay.className = "kg-graph-overlay";
    stage.appendChild(overlay);
  }
  stage.classList.remove("is-loading", "is-error");
  stage.classList.add(`is-${state}`);
  const spin = state === "loading" ? `<span class="kg-spinner" aria-hidden="true"></span>` : "";
  overlay.innerHTML = `${spin}<p>${message || ""}</p>`;
}

function updateCounts(meta) {
  const n = document.getElementById("kgCountNodes");
  const e = document.getElementById("kgCountEdges");
  if (n) n.textContent = String((meta && meta.node_count) || 0);
  if (e) e.textContent = String((meta && meta.edge_count) || 0);
}

let toastTimer = 0;
function setStatus(text) {
  const el = document.getElementById("kgStatus");
  if (!el) return;
  if (!text) {
    el.hidden = true;
    el.classList.remove("is-on");
    el.textContent = "";
    return;
  }
  el.hidden = false;
  el.textContent = text;
  el.classList.add("is-on");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.classList.remove("is-on");
  }, 2600);
}

function setPathModeUi(on, a, b) {
  const chip = document.getElementById("kgPathChip");
  const btn = document.getElementById("kgPathMode");
  if (btn) btn.classList.toggle("is-on", !!on);
  if (!chip) return;
  if (!on) {
    chip.hidden = true;
    chip.textContent = "";
    return;
  }
  chip.hidden = false;
  chip.textContent = !a ? "路径模式 · 选择起点" : !b ? "路径模式 · 再选终点" : "路径计算中…";
}

function pulseInspector() {
  const insp = document.getElementById("kgInspector");
  if (!insp) return;
  insp.classList.remove("is-enter");
  void insp.offsetWidth;
  insp.classList.add("is-enter");
}

function boot() {
  // Mutual exclusion with Vue Island — never double-init the same container.
  if (
    document.documentElement.getAttribute("data-kg-graph-runtime") === "island" ||
    document.querySelector('[data-kg-runtime="island"] #kgCy') ||
    document.getElementById("kg-island-graph")?.querySelector("#kgCy")
  ) {
    console.warn("[MeshKgExplorer] island runtime active; skip legacy boot");
    return null;
  }
  const explorer = document.getElementById("kgExplorer");
  if (explorer) explorer.setAttribute("data-kg-runtime", "legacy");
  document.documentElement.setAttribute("data-kg-graph-runtime", "legacy");

  const stage = document.getElementById("kgStage") || document.querySelector(".kgx-stage");
  const container = document.getElementById("kgCy");
  const raw = document.getElementById("kgGraphData");
  const detailEl = document.getElementById("kgDetail");
  const hoverCard = document.getElementById("kgHoverCard");
  if (!container) return null;

  document.getElementById("kgxNavToggle")?.addEventListener("click", () => {
    if (window.matchMedia("(max-width: 900px)").matches) {
      document.body.classList.toggle("kg-nav-open");
    } else {
      document.body.classList.toggle("kg-collapsed");
      try {
        localStorage.setItem(
          "mesh_kg_collapsed",
          document.body.classList.contains("kg-collapsed") ? "1" : "0"
        );
      } catch (_) {}
    }
  });

  if (typeof window.cytoscape !== "function") {
    setStageState(stage, "error", "图谱引擎未加载（Cytoscape）。请刷新重试。");
    return null;
  }

  const initial = parseJsonScript(raw) || { nodes: [], edges: [], meta: {} };
  let summary = summarizeGraph(initial);
  const panel = createPanel(detailEl);
  let engine;
  let minimap;
  let pathMode = false;
  let pathA = "";
  let pathB = "";

  try {
    engine = createEngine(container);
  } catch (err) {
    setStageState(stage, "error", `初始化失败：${err.message || err}`);
    return null;
  }

  const cy = () => engine.getCy();

  function hideHover() {
    if (!hoverCard) return;
    hoverCard.hidden = true;
    hoverCard.classList.remove("is-on");
  }

  function showHover(node, renderedPos) {
    if (!hoverCard || !stage) return;
    const meta = node.data("meta") || {};
    hoverCard.innerHTML = `<div class="t">${escapeHtml(meta.name || node.data("label") || "")}</div>
      <div class="m"><span>${escapeHtml(meta.kind_label || meta.kind || "")}</span>
      <span>·</span><span>度 ${escapeHtml(String(meta.degree ?? node.data("degree") ?? 0))}</span>
      <span>·</span><span>${escapeHtml(meta.source || "")}</span></div>`;
    const rect = stage.getBoundingClientRect();
    const x = Math.min(rect.width - 180, Math.max(12, renderedPos.x + 14));
    const y = Math.min(rect.height - 80, Math.max(12, renderedPos.y + 14));
    hoverCard.style.left = `${x}px`;
    hoverCard.style.top = `${y}px`;
    hoverCard.hidden = false;
    hoverCard.classList.add("is-on");
  }

  function refreshOverview() {
    const snap = engine.snapshot ? engine.snapshot() : initial;
    summary = summarizeGraph({
      nodes: snap.nodes,
      edges: snap.edges,
      meta: {
        ...(initial.meta || {}),
        ...(snap.meta || {}),
        live_nodes: snap.nodes.filter((n) => n.source === "live").length,
        derived_nodes: snap.nodes.filter((n) => n.source === "derived").length,
      },
    });
    updateCounts({ node_count: summary.nodeCount, edge_count: summary.edgeCount });
    panel.showOverview(summary, {
      onFocus: (id) => {
        const n = cy() && cy().getElementById(id);
        if (n && n.nonempty()) enrichAndShowNode(n);
      },
    });
    pulseInspector();
  }

  function nodeHandlers(meta) {
    return {
      onExpand: () => expandNode(meta.id),
      onCollapse: () => {
        const r = engine.collapseNode(meta.id);
        setStatus(r.note || (r.removed ? `已折叠 ${r.removed} 个节点` : "无可折叠节点"));
        refreshOverview();
        const n = cy().getElementById(meta.id);
        if (n.nonempty()) enrichAndShowNode(n);
      },
      onOpenRelation: async (rid) => {
        const ed = cy() && cy().getElementById(rid);
        if (ed && ed.nonempty()) enrichAndShowEdge(ed);
        else {
          try {
            const res = await fetchRelation(rid);
            if (res?.relation) {
              panel.showEdge(
                {
                  ...res.relation,
                  source: res.relation.source_entity,
                  target: res.relation.target_entity,
                  issue: res.relation.issue_slug,
                  data_source: res.relation.source,
                },
                edgeHandlers()
              );
              pulseInspector();
            }
          } catch (err) {
            panel.showError(err.message || "relation_not_found");
          }
        }
      },
    };
  }

  function edgeHandlers() {
    return {
      onFocusNode: (id) => {
        const n = cy() && cy().getElementById(id);
        if (n && n.nonempty()) enrichAndShowNode(n);
      },
      onHighlightEdge: (id) => engine.focusEdge(id),
      onPathEnds: (a, b) => {
        const res = engine.highlightPath(a, b);
        setStatus(res.ok ? `路径 ${res.hops} 跳 · ${res.edges} 边` : "两端无连通路径");
      },
    };
  }

  async function enrichAndShowNode(node) {
    hideHover();
    const meta = { ...(node.data("meta") || {}), id: node.id(), degree: node.data("degree") };
    panel.showNode(meta, nodeHandlers(meta));
    pulseInspector();
    engine.focusNode(node);
    try {
      const res = await fetchEntity(meta.id);
      if (res?.entity) {
        panel.showNode(
          {
            ...meta,
            ...res.entity,
            degree: res.entity.relation_count ?? meta.degree,
          },
          nodeHandlers(meta)
        );
      }
    } catch (_) {}
  }

  async function enrichAndShowEdge(edge) {
    hideHover();
    const meta = { ...(edge.data("meta") || {}), id: edge.id() };
    panel.showEdge(meta, edgeHandlers());
    pulseInspector();
    engine.focusEdge(edge);
    try {
      const res = await fetchRelation(meta.id);
      if (res?.relation) {
        const r = res.relation;
        panel.showEdge(
          {
            ...meta,
            title: r.title,
            body: r.body,
            type: r.type,
            type_label: r.type_label,
            confidence: r.confidence,
            weak: r.weak,
            issue: r.issue_slug,
            issue_label: r.issue_label,
            source_name: r.source_name,
            target_name: r.target_name,
            source: r.source_entity,
            target: r.target_entity,
            data_source: r.source,
          },
          edgeHandlers()
        );
      }
    } catch (err) {
      panel.showError(`关系详情不可用：${err.message || "not_found"}`);
    }
  }

  async function expandNode(id) {
    if (!id || !cy()) return;
    panel.showLoading("展开关联…");
    setStageState(stage, "loading", "拉取邻域…");
    try {
      const res = await fetchNeighbors(id);
      const stats = engine.mergeNeighborhood(res);
      setStageState(stage, null);
      const node = cy().getElementById(id);
      if (node.nonempty()) {
        await enrichAndShowNode(node);
        setStatus(
          stats.addedNodes || stats.addedEdges
            ? `展开 +${stats.addedNodes} / +${stats.addedEdges}（位置保持稳定）`
            : "邻域已在画布中"
        );
      }
      updateCounts({ node_count: cy().nodes().length, edge_count: cy().edges().length });
      minimap?.redraw();
    } catch (err) {
      setStageState(stage, null);
      panel.showError(`展开失败：${err.message || err}`);
    }
  }

  function handleNodeTap(node) {
    if (pathMode) {
      if (!pathA || (pathA && pathB)) {
        pathA = node.id();
        pathB = "";
        engine.clearFocus();
        node.addClass("path-end pulse");
        setPathModeUi(true, pathA, pathB);
        setStatus("已选起点");
        return;
      }
      pathB = node.id();
      setPathModeUi(true, pathA, pathB);
      const res = engine.highlightPath(pathA, pathB);
      if (!res.ok) {
        setStatus("无连通路径，请重选终点");
        pathB = "";
        setPathModeUi(true, pathA, pathB);
        return;
      }
      setStatus(`路径 ${res.hops} 跳 · ${res.edges} 边`);
      pathMode = false;
      setPathModeUi(false);
      return;
    }
    enrichAndShowNode(node);
  }

  if (!(initial.nodes || []).length) {
    setStageState(stage, "empty", "暂无图谱数据。请先上线含关系卡的周报。");
    panel.showOverview(summary);
  } else {
    setStageState(stage, null);
    engine.init(initial);
    updateCounts(initial.meta || {});
    refreshOverview();
    minimap = createMinimap(document.getElementById("kgMinimap"), engine);
    minimap.bind();
  }

  const instance = cy();
  if (instance) {
    instance.on("tap", "node", (evt) => handleNodeTap(evt.target));
    instance.on("tap", "edge", (evt) => {
      if (pathMode) return;
      enrichAndShowEdge(evt.target);
    });
    instance.on("tap", (evt) => {
      if (evt.target === instance) {
        if (pathMode) return;
        hideHover();
        engine.clearFocus();
        refreshOverview();
      }
    });
    instance.on("mouseover", "node", (evt) => {
      if (pathMode) return;
      const n = evt.target;
      showHover(n, n.renderedPosition());
      // soft local highlight without stealing selection
      if (!n.hasClass("pulse")) {
        n.connectedEdges().addClass("hover");
      }
    });
    instance.on("mouseout", "node", (evt) => {
      hideHover();
      evt.target.connectedEdges().removeClass("hover");
    });
    instance.on("mousemove", "node", (evt) => {
      if (hoverCard && !hoverCard.hidden) {
        showHover(evt.target, evt.target.renderedPosition());
      }
    });
  }

  const search = document.getElementById("kgGraphSearch");
  const runSearch = () => {
    if (!cy()) return;
    const hits = engine.searchNodes(search.value);
    if (hits?.length) {
      pathMode = false;
      setPathModeUi(false);
      enrichAndShowNode(hits[0]);
      setStatus(`定位 · ${hits[0].data("label")}`);
    } else {
      setStatus("未找到匹配实体");
    }
  };
  search?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      runSearch();
    }
  });
  document.getElementById("kgGraphSearchBtn")?.addEventListener("click", runSearch);

  const kindSel = document.getElementById("kgKindFilter");
  const relSel = document.getElementById("kgRelFilter");
  const applyUiFilters = () => {
    if (!cy()) return;
    engine.applyFilters({ kind: kindSel?.value || "", relType: relSel?.value || "" });
    minimap?.redraw();
  };
  kindSel?.addEventListener("change", applyUiFilters);
  relSel?.addEventListener("change", applyUiFilters);

  document.querySelectorAll("[data-kg-layout]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-kg-layout]").forEach((b) => b.classList.remove("is-on"));
      btn.classList.add("is-on");
      engine.runLayout(btn.getAttribute("data-kg-layout") || "cose");
      setStatus(`布局 · ${btn.title || btn.textContent.trim()}`);
    });
  });

  document.getElementById("kgFit")?.addEventListener("click", () => {
    engine.fit();
    setStatus("已适配");
  });
  document.getElementById("kgClearFocus")?.addEventListener("click", () => {
    pathMode = false;
    pathA = pathB = "";
    setPathModeUi(false);
    hideHover();
    engine.clearFocus();
    refreshOverview();
    setStatus("焦点已重置");
  });
  document.getElementById("kgExpandSelected")?.addEventListener("click", () => {
    const sel = cy()?.nodes(".pulse").nodes();
    if (!sel?.length) {
      setStatus("请先选中节点");
      return;
    }
    expandNode(sel[0].id());
  });
  document.getElementById("kgCollapseSelected")?.addEventListener("click", () => {
    const sel = cy()?.nodes(".pulse").nodes();
    if (!sel?.length) {
      setStatus("请先选中中心节点");
      return;
    }
    const r = engine.collapseNode(sel[0].id());
    setStatus(r.note || (r.removed ? `折叠 ${r.removed}` : "无可折叠节点"));
    refreshOverview();
  });
  document.getElementById("kgPathMode")?.addEventListener("click", () => {
    pathMode = !pathMode;
    pathA = pathB = "";
    engine.clearFocus();
    setPathModeUi(pathMode, pathA, pathB);
    setStatus(pathMode ? "路径探索开启" : "路径探索关闭");
  });
  document.getElementById("kgFullscreen")?.addEventListener("click", async () => {
    if (!explorer) return;
    try {
      if (!document.fullscreenElement) {
        await explorer.requestFullscreen();
        explorer.classList.add("is-fullscreen");
      } else {
        await document.exitFullscreen();
      }
    } catch (_) {
      explorer.classList.toggle("is-fullscreen");
    }
    setTimeout(() => {
      engine.resize();
      engine.fit();
      minimap?.sizeCanvas();
      minimap?.redraw();
    }, 90);
  });
  document.addEventListener("fullscreenchange", () => {
    if (!document.fullscreenElement) explorer?.classList.remove("is-fullscreen");
    engine.resize();
    minimap?.redraw();
  });

  const focusId = qs("focus") || initial.meta?.focus || "";
  if (focusId && cy()) {
    const node = cy().getElementById(focusId);
    if (node.nonempty()) enrichAndShowNode(node);
    else setStatus(`深链节点不在子图`);
  }

  function teardown() {
    hideHover();
    minimap?.destroy();
    engine.destroy();
    window.MeshKgExplorer = null;
  }
  window.MeshKgExplorer = { engine, teardown, expandNode };
  window.addEventListener("pagehide", teardown, { once: true });
  return { engine, teardown };
}

const app = boot();
export default app;
