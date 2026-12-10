/**
 * Mesh KG Graph Explorer page entry (ESM).
 * Lifecycle: boot → bind → destroy on pagehide.
 */
import { fetchEntity, fetchNeighbors, fetchRelation } from "./api.js";
import { createEngine } from "./engine.js";
import { createPanel } from "./panel.js";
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
  if (n) n.textContent = `${(meta && meta.node_count) || 0} 节点`;
  if (e) e.textContent = `${(meta && meta.edge_count) || 0} 边`;
}

function boot() {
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
  const panel = createPanel(detailEl);
  let engine;

  try {
    engine = createEngine(container);
  } catch (err) {
    setStageState(stage, "error", `初始化失败：${err.message || err}`);
    return null;
  }

  const nodeCount = (initial.nodes || []).length;
  if (!nodeCount) {
    setStageState(
      stage,
      "empty",
      "暂无图谱数据。请先上线含关系卡的周报，或确认 entities 表有数据。"
    );
    panel.showIdle("当前无节点可展示。");
  } else {
    setStageState(stage, null);
    engine.init(initial);
    updateCounts(initial.meta || {});
    panel.showIdle();
  }

  const cy = () => engine.getCy();

  async function enrichAndShowNode(node) {
    const meta = { ...(node.data("meta") || {}), id: node.id(), degree: node.data("degree") };
    panel.showNode(meta, {
      onExpand: () => expandNode(meta.id),
    });
    engine.focusNode(node);
    try {
      const res = await fetchEntity(meta.id);
      if (res && res.entity) {
        panel.showNode(
          {
            ...meta,
            ...res.entity,
            degree: res.entity.relation_count ?? meta.degree,
          },
          { onExpand: () => expandNode(meta.id) }
        );
      }
    } catch (_) {
      /* keep canvas meta; entity may be derived-only */
    }
  }

  async function enrichAndShowEdge(edge) {
    const meta = { ...(edge.data("meta") || {}), id: edge.id() };
    panel.showEdge(meta, {
      onFocusNode: (id) => {
        const n = cy() && cy().getElementById(id);
        if (n && n.nonempty()) enrichAndShowNode(n);
      },
      onHighlightEdge: (id) => engine.focusEdge(id),
    });
    engine.focusEdge(edge);
    try {
      const res = await fetchRelation(meta.id);
      if (res && res.relation) {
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
          {
            onFocusNode: (id) => {
              const n = cy() && cy().getElementById(id);
              if (n && n.nonempty()) enrichAndShowNode(n);
            },
            onHighlightEdge: (id) => engine.focusEdge(id),
          }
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
        const note =
          stats.addedNodes || stats.addedEdges
            ? `已展开 +${stats.addedNodes} 节点 / +${stats.addedEdges} 边`
            : "邻域已在画布中";
        const tip = document.getElementById("kgExpandTip");
        if (tip) {
          tip.textContent = note;
          tip.hidden = false;
        }
      } else {
        panel.showIdle("展开完成，但中心节点不在当前画布。");
      }
      updateCounts({
        node_count: cy().nodes().length,
        edge_count: cy().edges().length,
      });
    } catch (err) {
      setStageState(stage, null);
      panel.showError(`展开失败：${err.message || err}`);
    }
  }

  function bindCyEvents() {
    const instance = cy();
    if (!instance) return;
    instance.on("tap", "node", (evt) => {
      enrichAndShowNode(evt.target);
    });
    instance.on("tap", "edge", (evt) => {
      enrichAndShowEdge(evt.target);
    });
    instance.on("tap", (evt) => {
      if (evt.target === instance) {
        engine.clearFocus();
        panel.showIdle();
      }
    });
  }

  bindCyEvents();

  const search = document.getElementById("kgGraphSearch");
  if (search) {
    const runSearch = () => {
      if (!cy()) return;
      const hits = engine.searchNodes(search.value);
      if (hits && hits.length) {
        enrichAndShowNode(hits[0]);
      } else {
        panel.showError("未找到匹配实体");
      }
    };
    search.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        runSearch();
      }
    });
    const btn = document.getElementById("kgGraphSearchBtn");
    if (btn) btn.addEventListener("click", runSearch);
  }

  const kindSel = document.getElementById("kgKindFilter");
  const relSel = document.getElementById("kgRelFilter");
  function applyUiFilters() {
    if (!cy()) return;
    engine.applyFilters({
      kind: (kindSel && kindSel.value) || "",
      relType: (relSel && relSel.value) || "",
    });
  }
  if (kindSel) kindSel.addEventListener("change", applyUiFilters);
  if (relSel) relSel.addEventListener("change", applyUiFilters);

  document.querySelectorAll("[data-kg-layout]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (!cy()) return;
      engine.runLayout(btn.getAttribute("data-kg-layout") || "cose");
    });
  });

  const fitBtn = document.getElementById("kgFit");
  if (fitBtn) fitBtn.addEventListener("click", () => engine.fit());

  const clearBtn = document.getElementById("kgClearFocus");
  if (clearBtn) {
    clearBtn.addEventListener("click", () => {
      engine.clearFocus();
      panel.showIdle();
    });
  }

  const expandBtn = document.getElementById("kgExpandSelected");
  if (expandBtn) {
    expandBtn.addEventListener("click", () => {
      const instance = cy();
      if (!instance) return;
      const sel = instance.nodes(".pulse, .highlight").filter((n) => n.isNode());
      const node = sel.length ? sel[0] : null;
      if (!node) {
        panel.showError("请先选中一个节点再展开");
        return;
      }
      expandNode(node.id());
    });
  }

  // Deep-link focus from ?focus= or SSR meta
  const focusId = qs("focus") || (initial.meta && initial.meta.focus) || "";
  if (focusId && cy()) {
    const node = cy().getElementById(focusId);
    if (node.nonempty()) {
      enrichAndShowNode(node);
    } else {
      panel.showError(`深链节点不在当前子图：${focusId}`);
    }
  }

  function teardown() {
    engine.destroy();
    window.MeshKgExplorer = null;
  }

  window.MeshKgExplorer = { engine, teardown, expandNode };
  window.addEventListener("pagehide", teardown, { once: true });

  return { engine, teardown };
}

const app = boot();
export default app;
