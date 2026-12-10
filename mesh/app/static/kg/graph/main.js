/**
 * Mesh KG Graph Explorer — product shell entry (ESM).
 */
import { fetchEntity, fetchNeighbors, fetchRelation } from "./api.js";
import { createEngine } from "./engine.js";
import { createMinimap } from "./minimap.js";
import { createPanel } from "./panel.js";
import { summarizeGraph } from "./theme.js";
import { parseJsonScript, qs } from "./util.js";

function setStageState(stage, state, message) {
  if (!stage) return;
  let overlay = stage.querySelector(".kg-graph-overlay");
  if (!state) {
    if (overlay) overlay.remove();
    stage.classList.remove("is-loading", "is-empty", "is-error");
    return;
  }
  if (!overlay) {
    overlay = document.createElement("div");
    overlay.className = "kg-graph-overlay";
    stage.appendChild(overlay);
  }
  stage.classList.remove("is-loading", "is-empty", "is-error");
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

function setStatus(text) {
  const el = document.getElementById("kgStatus");
  if (el) el.textContent = text || "";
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
  chip.textContent = !a
    ? "路径模式：选择起点"
    : !b
      ? `路径模式：起点已选 · 再选终点`
      : "路径模式：计算中…";
}

function boot() {
  const explorer = document.getElementById("kgExplorer");
  const stage = document.querySelector(".kg-graph-stage");
  const container = document.getElementById("kgCy");
  const raw = document.getElementById("kgGraphData");
  const detailEl = document.getElementById("kgDetail");
  if (!container) return null;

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
  }

  function nodeHandlers(meta) {
    return {
      onExpand: () => expandNode(meta.id),
      onCollapse: () => {
        const r = engine.collapseNode(meta.id);
        setStatus(r.note || (r.removed ? `已折叠 ${r.removed} 个展开节点` : "无可折叠节点"));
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
        if (!res.ok) setStatus(res.reason === "no_path" ? "两端之间无连通路径" : "无法计算路径");
        else setStatus(`路径 ${res.hops} 跳 · ${res.edges} 条边`);
      },
    };
  }

  async function enrichAndShowNode(node) {
    const meta = { ...(node.data("meta") || {}), id: node.id(), degree: node.data("degree") };
    panel.showNode(meta, nodeHandlers(meta));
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
    const meta = { ...(edge.data("meta") || {}), id: edge.id() };
    panel.showEdge(meta, edgeHandlers());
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
    panel.showLoading("展开关联节点…");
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
            ? `展开 +${stats.addedNodes} 节点 / +${stats.addedEdges} 边`
            : "邻域已在画布中"
        );
      }
      updateCounts({ node_count: cy().nodes().length, edge_count: cy().edges().length });
      if (minimap) minimap.redraw();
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
        setStatus("已选起点，请再选终点");
        return;
      }
      pathB = node.id();
      setPathModeUi(true, pathA, pathB);
      const res = engine.highlightPath(pathA, pathB);
      if (!res.ok) {
        setStatus(res.reason === "no_path" ? "无连通路径，请重选终点" : "路径计算失败");
        pathB = "";
        setPathModeUi(true, pathA, pathB);
        return;
      }
      setStatus(`路径 ${res.hops} 跳 · ${res.edges} 条边`);
      setPathModeUi(true, pathA, pathB);
      pathMode = false;
      setPathModeUi(false);
      return;
    }
    enrichAndShowNode(node);
  }

  // boot graph
  if (!(initial.nodes || []).length) {
    setStageState(stage, "empty", "暂无图谱数据。请先上线含关系卡的周报，或确认 entities 表有数据。");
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
        engine.clearFocus();
        refreshOverview();
        setStatus("");
      }
    });
  }

  // toolbar
  const search = document.getElementById("kgGraphSearch");
  const runSearch = () => {
    if (!cy()) return;
    const hits = engine.searchNodes(search.value);
    if (hits && hits.length) {
      pathMode = false;
      setPathModeUi(false);
      enrichAndShowNode(hits[0]);
      setStatus(`定位到 ${hits[0].data("label")}`);
    } else {
      panel.showError("未找到匹配实体");
    }
  };
  if (search) {
    search.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        runSearch();
      }
    });
  }
  document.getElementById("kgGraphSearchBtn")?.addEventListener("click", runSearch);

  const kindSel = document.getElementById("kgKindFilter");
  const relSel = document.getElementById("kgRelFilter");
  const applyUiFilters = () => {
    if (!cy()) return;
    engine.applyFilters({
      kind: kindSel?.value || "",
      relType: relSel?.value || "",
    });
    if (minimap) minimap.redraw();
  };
  kindSel?.addEventListener("change", applyUiFilters);
  relSel?.addEventListener("change", applyUiFilters);

  document.querySelectorAll("[data-kg-layout]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-kg-layout]").forEach((b) => b.classList.remove("is-on"));
      btn.classList.add("is-on");
      engine.runLayout(btn.getAttribute("data-kg-layout") || "cose");
      setStatus(`布局：${btn.textContent.trim()}`);
    });
  });

  document.getElementById("kgFit")?.addEventListener("click", () => {
    engine.fit();
    setStatus("已适配画布");
  });

  document.getElementById("kgClearFocus")?.addEventListener("click", () => {
    pathMode = false;
    pathA = pathB = "";
    setPathModeUi(false);
    engine.clearFocus();
    refreshOverview();
    setStatus("已重置视图焦点");
  });

  document.getElementById("kgExpandSelected")?.addEventListener("click", () => {
    const inst = cy();
    if (!inst) return;
    const sel = inst.nodes(".pulse, .highlight").nodes();
    if (!sel.length) {
      setStatus("请先选中一个节点");
      return;
    }
    expandNode(sel[0].id());
  });

  document.getElementById("kgCollapseSelected")?.addEventListener("click", () => {
    const inst = cy();
    if (!inst) return;
    const sel = inst.nodes(".pulse").nodes();
    const id = sel.length ? sel[0].id() : "";
    if (!id) {
      setStatus("请先选中中心节点");
      return;
    }
    const r = engine.collapseNode(id);
    setStatus(r.note || (r.removed ? `已折叠 ${r.removed} 个节点` : "无可折叠节点"));
    refreshOverview();
  });

  document.getElementById("kgPathMode")?.addEventListener("click", () => {
    pathMode = !pathMode;
    pathA = pathB = "";
    engine.clearFocus();
    setPathModeUi(pathMode, pathA, pathB);
    setStatus(pathMode ? "路径探索已开启" : "路径探索已关闭");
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
    }, 80);
  });

  document.addEventListener("fullscreenchange", () => {
    if (!document.fullscreenElement) explorer?.classList.remove("is-fullscreen");
    engine.resize();
    minimap?.redraw();
  });

  // deep link
  const focusId = qs("focus") || initial.meta?.focus || "";
  if (focusId && cy()) {
    const node = cy().getElementById(focusId);
    if (node.nonempty()) enrichAndShowNode(node);
    else setStatus(`深链节点不在当前子图：${focusId}`);
  }

  function teardown() {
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
